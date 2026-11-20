"""Ordering must not displace later tasting quotes and closeup candidates."""

import unittest
import copy

from dish_evidence import extract_dish_evidence
from dish_images import select_presentation_images
from video_analyzer import frame_pts_from_log, spread_sample_times


class TastingEpisodeTests(unittest.TestCase):
    def test_recommendation_cannot_reinsert_sharp_early_ordering_image(self):
        prefix = 'analysis-work/BV123/'
        early, shown = prefix+'order.jpg', prefix+'dish.jpg'
        candidates = extract_dish_evidence([
            {'source':'ocr','time':44.5,'text':'萝卜干煎鸡蛋28','image':early},
            {'source':'ocr','time':136.25,'text':'萝卜干煎鸡蛋28','image':shown},
        ])['candidates']
        # The retained dish introduction is the later tasting episode.
        candidates[0]['sourceTime'] = 136.25
        candidates[0]['priceTime'] = 136.25
        profiles = {early:{'kind':'detail-candidate','sharpness':99999,'faceRatio':.01},
                    shown:{'kind':'detail-candidate','sharpness':30,'faceRatio':0}}
        item = select_presentation_images(candidates,{early:44.5,shown:136.25},profiles)[0]
        self.assertTrue(item['recommended'])
        self.assertEqual(item['image'],shown)
        self.assertEqual(item['imageSelection']['status'],'suggested')
        self.assertEqual((item['sourceTime'],item['priceTime']),(136.25,136.25))
        self.assertNotIn(early,[r['image'] for r in item['imageCandidates']])
        from dish_quality import apply_quality
        for ratio in (None,.001):
            invalid = copy.deepcopy(item)
            rejected = apply_quality([invalid],'BV123',{shown:{**profiles[shown],'faceRatio':ratio}})[0]
            self.assertFalse(rejected['recommended'])
            self.assertFalse(rejected['image'])

    def candidates(self, early="一个牛杂面", later="牛杂面25"):
        return extract_dish_evidence([
            {"source": "ocr", "time": 9, "text": early, "image": "order.jpg"},
            {"source": "ocr", "time": 42, "text": later, "image": "quote.jpg"},
        ])["candidates"]

    def test_late_quote_attaches_price_and_preserves_early_order(self):
        item = self.candidates()[0]
        self.assertEqual(item["price"], 25)
        self.assertEqual(item["priceEvidence"], "牛杂面25")
        self.assertEqual(item["sourceTime"], 42)
        self.assertEqual({record["phase"] for record in item["observations"]}, {"order", "presentation"})

    def test_priced_order_still_does_not_override_later_presentation(self):
        item = self.candidates("来一份牛杂面25")[0]
        self.assertEqual(item["sourceTime"], 42)
        self.assertEqual(item["image"], "quote.jpg")

    def test_nearby_detail_frame_wins_over_person_and_order(self):
        candidates = self.candidates()
        frames = {"order.jpg": 9, "quote.jpg": 42, "detail.jpg": 43, "next-dish.jpg": 58}
        profiles = {"order.jpg": {"kind": "person-shot", "sharpness": 80}, "quote.jpg": {"kind": "person-shot", "sharpness": 80}, "detail.jpg": {"kind": "detail-candidate", "sharpness": 80}, "next-dish.jpg": {"kind": "detail-candidate", "sharpness": 200}}
        item = select_presentation_images(candidates, frames, profiles)[0]
        self.assertEqual(item["image"], "")
        self.assertIsNone(item["imageTime"])
        self.assertEqual(item["sourceTime"], 42)
        self.assertEqual(item["priceTime"], 42)
        self.assertEqual(item["orderTimes"], [9])
        self.assertEqual(item["imageSelection"]["status"], "needs-human-selection")
        self.assertIn("detail.jpg", [entry["image"] for entry in item["imageCandidates"]])
        self.assertFalse(any(frame["image"] == "order.jpg" for frame in item["imageCandidates"]))

    def test_image_search_stays_near_each_dish_caption(self):
        candidates = extract_dish_evidence([
            {"source": "ocr", "time": 48.5, "text": "三十栋炒卤肉37", "image": "pork.jpg"},
            {"source": "ocr", "time": 71.81, "text": "萝卜酸菜炒粉皮19", "image": "noodles.jpg"},
        ]) ["candidates"]
        frames = {"pork.jpg": 48.5, "noodles.jpg": 71.81}
        profiles = {image: {"kind": "detail-candidate", "sharpness": 100} for image in frames}
        selected = select_presentation_images(candidates, frames, profiles)
        by_name = {item["baseName"]: item for item in selected}
        self.assertEqual(by_name["三十栋炒卤肉"]["image"], "")
        self.assertEqual(by_name["萝卜酸菜炒粉皮"]["image"], "")
        self.assertEqual(by_name["三十栋炒卤肉"]["imageSelection"]["status"], "needs-human-selection")
        self.assertEqual(by_name["萝卜酸菜炒粉皮"]["imageSelection"]["status"], "needs-human-selection")
        self.assertIn("pork.jpg", [item["image"] for item in by_name["三十栋炒卤肉"]["imageCandidates"]])
        self.assertIn("noodles.jpg", [item["image"] for item in by_name["萝卜酸菜炒粉皮"]["imageCandidates"]])

    def test_only_order_has_no_automatic_main_picture(self):
        candidates = [{
            "name": "牛杂面", "baseName": "牛杂面", "sourceTime": 9,
            "observations": [
                {"time": 9, "phase": "order", "text": "一个牛杂面"},
                {"time": 15, "phase": "order", "text": "一个牛杂面"},
            ],
            "imageCandidates": [
                {"image": "order.jpg", "time": 9, "phase": "order"},
                {"image": "order-later.jpg", "time": 15, "phase": "order"},
            ],
        }]
        item = select_presentation_images(candidates, {"order.jpg": 9, "order-later.jpg": 15}, {"order.jpg": {"kind": "person-shot"}, "order-later.jpg": {"kind": "person-shot"}})[0]
        self.assertEqual(item["image"], "")
        self.assertIsNone(item["imageTime"])
        self.assertEqual(item["imageSelection"]["status"], "needs-presentation")

    def test_no_cross_dish_picture_selection(self):
        candidates = self.candidates()
        candidates.extend(extract_dish_evidence([{"source": "ocr", "time": 43, "text": "牛排19", "image": "steak.jpg"}])["candidates"])
        item = select_presentation_images(candidates, {"quote.jpg": 42, "steak.jpg": 43}, {"quote.jpg": {"kind": "person-shot"}, "steak.jpg": {"kind": "detail-candidate"}})[0]
        self.assertEqual(item["image"], "")

    def test_repeated_caption_does_not_import_images_from_an_earlier_episode(self):
        candidate = {
            "name": "个别几个潮汕菜", "baseName": "个别几个潮汕菜", "sourceTime": 279,
            "observations": [
                {"time": 2.0, "phase": "presentation", "text": "个别几个潮汕菜"},
                {"time": 278.5, "phase": "presentation", "text": "个别几个潮汕菜"},
                {"time": 279.0, "phase": "presentation", "text": "个别几个潮汕菜"},
            ],
            "imageCandidates": [
                {"image": "opening.jpg", "time": 2.0, "phase": "presentation"},
                {"image": "current.jpg", "time": 278.5, "phase": "presentation"},
                {"image": "current-2.jpg", "time": 279.0, "phase": "presentation"},
            ],
        }
        selected = select_presentation_images([candidate], {}, {})[0]
        self.assertEqual({item["image"] for item in selected["imageCandidates"]}, {"current.jpg", "current-2.jpg"})

    def test_sampling_budget_spans_whole_video(self):
        selected = spread_sample_times(range(200))
        self.assertEqual(len(selected), 48)
        self.assertEqual(selected[0], 0)
        self.assertEqual(selected[-1], 199)

    def test_original_frame_pts_not_index_are_preserved(self):
        log = "[showinfo] n: 0 pts: 42 pts_time:42.05 duration: 1\n[showinfo] n: 1 pts: 43 pts_time:43.067 duration: 1\n"
        self.assertEqual(frame_pts_from_log(log), [42.05, 43.067])


if __name__ == "__main__":
    unittest.main()
