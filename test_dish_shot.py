import unittest

from dish_shot import attach, caption_reader, choose, frames_in, names_dish

WINDOW = {"start": 41.0, "end": 59.0}


def frame_times(*pairs):
    return {image: moment for image, moment in pairs}


class FrameIndexTests(unittest.TestCase):
    def test_only_frames_inside_the_window(self):
        times = frame_times(("a.jpg", 10.0), ("b.jpg", 45.0), ("c.jpg", 59.0), ("d.jpg", 70.0))
        self.assertEqual([image for _, image in frames_in(WINDOW, times)], ["b.jpg", "c.jpg"])

    def test_frames_come_back_in_time_order(self):
        times = frame_times(("late.jpg", 50.0), ("early.jpg", 42.0))
        self.assertEqual([image for _, image in frames_in(WINDOW, times)], ["early.jpg", "late.jpg"])

    def test_empty_inputs_are_safe(self):
        self.assertEqual(frames_in(None, {}), [])
        self.assertEqual(frames_in(WINDOW, None), [])


class ChooseTests(unittest.TestCase):
    def test_lowest_face_ratio_wins(self):
        times = frame_times(("face.jpg", 45.0), ("plate.jpg", 46.0))
        profiles = {
            "face.jpg": {"faceRatio": 0.31, "sharpness": 4000.0},
            "plate.jpg": {"faceRatio": 0.004, "sharpness": 1200.0},
        }
        shot = choose(WINDOW, times, profiles)
        self.assertEqual(shot["image"], "plate.jpg")
        self.assertEqual(shot["relief"], "table")

    def test_black_frames_are_skipped(self):
        times = frame_times(("black.jpg", 45.0), ("plate.jpg", 46.0))
        profiles = {
            "black.jpg": {"faceRatio": 0.0, "sharpness": 10.0, "blackFrame": True},
            "plate.jpg": {"faceRatio": 0.05, "sharpness": 900.0},
        }
        self.assertEqual(choose(WINDOW, times, profiles)["image"], "plate.jpg")

    def test_a_frame_with_no_face_is_labelled_clear(self):
        times = frame_times(("plate.jpg", 45.0))
        self.assertEqual(choose(WINDOW, times, {"plate.jpg": {"faceRatio": 0.0}})["relief"], "clear")

    def test_a_talking_head_is_labelled_crowded(self):
        times = frame_times(("face.jpg", 45.0))
        self.assertEqual(choose(WINDOW, times, {"face.jpg": {"faceRatio": 0.2}})["relief"], "crowded")

    def test_no_frame_in_the_window_is_none(self):
        self.assertIsNone(choose(WINDOW, frame_times(("a.jpg", 5.0)), {}))


class AttachTests(unittest.TestCase):
    def test_a_row_with_a_picture_is_left_alone(self):
        rows = [{"image": "chosen.jpg", "imageTime": 12.0}]
        filled = attach(rows, [dict(WINDOW, actions=2, verdicts=1, texts=[])], frame_times(("b.jpg", 45.0)),
                        {"b.jpg": {"faceRatio": 0.0}})
        self.assertEqual(filled, 0)
        self.assertEqual(rows[0]["image"], "chosen.jpg")

    def test_a_row_without_a_picture_borrows_from_the_eating_window(self):
        rows = [{"image": "", "sourceTime": 45.0}]
        filled = attach(rows, [dict(WINDOW, actions=2, verdicts=1, texts=[])], frame_times(("b.jpg", 45.0)),
                        {"b.jpg": {"faceRatio": 0.03}})
        self.assertEqual(filled, 1)
        self.assertEqual(rows[0]["image"], "b.jpg")
        self.assertEqual(rows[0]["imageSource"], "eat-window")
        self.assertEqual(rows[0]["imageSelection"]["status"], "eat-window-proposal")
        self.assertTrue(rows[0]["imageSelection"]["manualReviewRequired"])

    def test_a_row_outside_every_window_gets_nothing(self):
        rows = [{"image": "", "sourceTime": 300.0}]
        filled = attach(rows, [dict(WINDOW, actions=1, verdicts=0, texts=[])], frame_times(("b.jpg", 45.0)), {})
        self.assertEqual(filled, 0)
        self.assertEqual(rows[0]["image"], "")


class CaptionTests(unittest.TestCase):
    def test_nearest_frame_text_wins(self):
        read = caption_reader([{"time": 44.0, "text": "裹上粉子"}, {"time": 50.0, "text": "大酥肉 28"}])
        self.assertEqual(read(44.2), "裹上粉子")
        self.assertEqual(read(49.8), "大酥肉 28")

    def test_nothing_on_screen_is_empty(self):
        read = caption_reader([{"time": 44.0, "text": "裹上粉子"}])
        self.assertEqual(read(70.0), "")

    def test_no_cues_means_no_reader(self):
        self.assertIsNone(caption_reader([]))
        self.assertIsNone(caption_reader(None))

    def test_full_name_matches_through_punctuation(self):
        self.assertTrue(names_dish("bilibili 真探唐仁杰 仔姜肉丝30块", "仔姜肉丝"))
        self.assertTrue(names_dish("真探唐仁杰 鸭肠小份15", "鸭肠（小份）"))

    def test_one_clipped_character_still_matches_a_long_name(self):
        # OCR 常把行首或行尾吃掉一个字；只容忍"掐头/去尾"一格，中间的缺口不猜。
        self.assertTrue(names_dish("柴火瓦罐焗黄鳝饭98", "柴火瓦罐焗黄鳝饭"))
        self.assertTrue(names_dish("十栋炒卤肉 37", "三十栋炒卤肉"))
        self.assertFalse(names_dish("三栋炒卤肉 37", "三十栋炒卤肉"))

    def test_a_neighbouring_dish_does_not_claim_the_card(self):
        # 这是最要命的误配：把别人的菜卡当自己的主图。
        self.assertFalse(names_dish("真探唐仁杰 炸鸡 25", "烤鸡"))
        self.assertFalse(names_dish("萝卜酸菜炒粉皮 19", "三十栋炒卤肉"))


class CaptionChooseTests(unittest.TestCase):
    def test_the_frame_that_names_the_dish_wins(self):
        times = frame_times(("lobby.jpg", 45.0), ("card.jpg", 46.0))
        profiles = {"lobby.jpg": {"faceRatio": 0.0, "sharpness": 3000.0},
                    "card.jpg": {"faceRatio": 0.05, "sharpness": 900.0}}
        captions = {45.0: "没啥玩意啊", 46.0: "仔姜肉丝30块"}
        read = lambda moment: captions.get(round(moment, 2), "")
        shot = choose(WINDOW, times, profiles, caption_at=read, name="仔姜肉丝")
        self.assertEqual(shot["image"], "card.jpg")
        self.assertEqual(shot["reason"], "caption")

    def test_a_frame_that_names_another_dish_is_avoided(self):
        times = frame_times(("other.jpg", 45.0), ("neutral.jpg", 46.0))
        profiles = {"other.jpg": {"faceRatio": 0.0, "sharpness": 3000.0},
                    "neutral.jpg": {"faceRatio": 0.2, "sharpness": 900.0}}
        captions = {45.0: "萝卜酸菜炒粉皮 19", 46.0: "这个肉有点醒味"}
        read = lambda moment: captions.get(round(moment, 2), "")
        shot = choose(WINDOW, times, profiles, caption_at=read, name="三十栋炒卤肉",
                      blocked=["三十栋炒卤肉", "萝卜酸菜炒粉皮"])
        self.assertEqual(shot["image"], "neutral.jpg")

    def test_an_image_already_used_is_not_handed_out_twice(self):
        times = frame_times(("shared.jpg", 45.0), ("second.jpg", 47.0))
        profiles = {"shared.jpg": {"faceRatio": 0.0, "sharpness": 3000.0},
                    "second.jpg": {"faceRatio": 0.01, "sharpness": 900.0}}
        shot = choose(WINDOW, times, profiles, name="银贝", used={"shared.jpg"})
        self.assertEqual(shot["image"], "second.jpg")

    def test_a_talking_head_with_the_right_name_is_not_the_dish(self):
        # 山庄猪杂 252 s：字幕写着"猪杂"，画面是主持人特写。点名不等于拍到菜。
        times = frame_times(("face.jpg", 45.0), ("plate.jpg", 50.0))
        profiles = {"face.jpg": {"faceRatio": 0.32, "sharpness": 3000.0},
                    "plate.jpg": {"faceRatio": 0.01, "sharpness": 900.0}}
        captions = {45.0: "猪杂", 50.0: "洗得挺干净的"}
        read = lambda moment: captions.get(round(moment, 2), "")
        shot = choose(WINDOW, times, profiles, caption_at=read, name="猪杂")
        self.assertEqual(shot["image"], "plate.jpg")
        self.assertEqual(shot["reason"], "eat-window")

    def test_a_shopfront_sign_is_not_the_dish(self):
        # 郝大妈餐厅 7 s：字幕「吃豆腐煎牛肉」，画面是「餐厅 订餐 洗手间」门头。
        times = frame_times(("sign.jpg", 7.0), ("plate.jpg", 40.0))
        profiles = {"sign.jpg": {"faceRatio": 0.0, "sharpness": 3000.0},
                    "plate.jpg": {"faceRatio": 0.01, "sharpness": 900.0}}
        captions = {7.0: "真探唐仁杰 餐厅 订餐 吃豆腐煎牛肉 洗手间", 40.0: "这块豆腐挺嫩"}
        read = lambda moment: captions.get(round(moment, 2), "")
        window = {"start": 5.0, "end": 45.0}
        shot = choose(window, times, profiles, caption_at=read, name="豆腐煎牛肉")
        self.assertEqual(shot["image"], "plate.jpg")
        self.assertEqual(shot["reason"], "eat-window")

    def test_no_caption_reader_keeps_the_old_behaviour(self):
        times = frame_times(("face.jpg", 45.0), ("plate.jpg", 46.0))
        profiles = {"face.jpg": {"faceRatio": 0.31}, "plate.jpg": {"faceRatio": 0.004}}
        shot = choose(WINDOW, times, profiles)
        self.assertEqual(shot["image"], "plate.jpg")
        self.assertEqual(shot["reason"], "eat-window")


class AttachCaptionTests(unittest.TestCase):
    def test_attach_records_the_caption_it_anchored_on(self):
        rows = [{"image": "", "sourceTime": 45.0, "name": "仔姜肉丝"}]
        captions = caption_reader([{"time": 45.0, "text": "仔姜肉丝30块"}])
        attach(rows, [dict(WINDOW, actions=2, verdicts=1, texts=[])], frame_times(("card.jpg", 45.0)),
               {"card.jpg": {"faceRatio": 0.02}}, captions=captions)
        self.assertEqual(rows[0]["imageSelection"]["status"], "caption-anchored")
        self.assertEqual(rows[0]["imageSelection"]["caption"], "仔姜肉丝30块")
        # 自动挑的图仍然要人看一眼：字幕点名不等于画面就是这道菜。
        self.assertTrue(rows[0]["imageSelection"]["manualReviewRequired"])

    def test_two_dishes_do_not_share_one_photo(self):
        rows = [{"image": "", "sourceTime": 45.0, "name": "帝王蟹"},
                {"image": "", "sourceTime": 45.0, "name": "银贝"}]
        times = frame_times(("a.jpg", 45.0), ("b.jpg", 47.0))
        profiles = {"a.jpg": {"faceRatio": 0.0}, "b.jpg": {"faceRatio": 0.1}}
        attach(rows, [dict(WINDOW, actions=2, verdicts=1, texts=[])], times, profiles)
        self.assertNotEqual(rows[0]["image"], rows[1]["image"])


if __name__ == "__main__":
    unittest.main()
