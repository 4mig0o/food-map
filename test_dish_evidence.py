"""Regression cases taken from the Haodama and Abo failure reports."""

import copy
import unittest

import dish_evidence as evidence
import video_analyzer as analyzer


class VerbatimDishTests(unittest.TestCase):
    def extract(self, text, source="ocr", time=60.12):
        return evidence.extract_dish_evidence([{"source": source, "time": time, "text": text, "image": "analysis-work/BV14XtredEze/ocr-frames/frame-000021.jpg"}])

    def test_full_cooking_names_not_suffix_fragments(self):
        cases = [("仔姜肉丝30块", "仔姜肉丝", 30), ("豆腐煎牛肉48", "豆腐煎牛肉", 48),
                 ("干煸土豆丝15块", "干煸土豆丝", 15), ("这个叫白砍鸡48块", "白砍鸡", 48),
                 ("牛尾汤28啊", "牛尾汤", 28), ("干拌百叶30", "干拌百叶", 30)]
        for text, name, price in cases:
            with self.subTest(text=text):
                result = self.extract(text)
                self.assertEqual([item["name"] for item in result["candidates"]], [name])
                item = result["candidates"][0]
                self.assertEqual(item["price"], price)
                self.assertIn(item["baseName"], item["nameEvidence"])
                self.assertEqual(item["sourceTime"], 60.12)
                self.assertEqual(item["description"], "")

    def test_speech_misrecognitions_are_not_dish_cards(self):
        for text in ("这个点白砍鱼48块", "有点盖了汁的味道", "虽然鸡肉的口感咬", "干面土豆四十五块"):
            result = self.extract(text, source="speech")
            self.assertEqual(result["candidates"], [])
            self.assertEqual(result["speechClues"][0]["text"], text)

    def test_measures_ingredients_and_taste_are_not_prices_or_dishes(self):
        for text in ("蹄筋另一块牛肉", "这一块鸡皮的状态这个颜色", "粉条和一些肉", "也是毛肚", "红烧牛肉的味道", "三种东西60", "平时吃了十来块钱", "不会像咱们涮火锅", "辣椒还有肉"):
            with self.subTest(text=text):
                self.assertEqual(self.extract(text)["candidates"], [])

    def test_caption_size_filter_rejects_small_background_text(self):
        small = {"frameHeight": 1440, "box": [[10, 1098], [80, 1098], [80, 1128], [10, 1128]]}
        subtitle = {"frameHeight": 1440, "box": [[100, 1260], [500, 1260], [500, 1310], [100, 1310]]}
        large_centered_caption = {"frameHeight": 1440, "box": [[176, 844], [634, 846], [634, 913], [176, 911]]}
        self.assertFalse(analyzer.is_caption_sized_ocr_line(small))
        self.assertTrue(analyzer.is_caption_sized_ocr_line(subtitle))
        self.assertTrue(analyzer.is_caption_sized_ocr_line(large_centered_caption))
        self.assertEqual(analyzer.scaled_frame_height({"width": 1080, "height": 1920}), 1440)

    def test_exact_city_and_province_labels_are_not_dish_names(self):
        fields = {"province": "陕西", "city": "宝鸡"}
        self.assertTrue(analyzer.is_location_name_candidate("宝鸡", fields))
        self.assertTrue(analyzer.is_location_name_candidate("陕西宝鸡", fields))
        self.assertFalse(analyzer.is_location_name_candidate("宝鸡炒面", fields))

    def test_visual_name_is_not_corrected_by_speech_aliases(self):
        # The extractor must preserve what the caption actually says.
        item = self.extract("白砍鸡48块")["candidates"][0]
        self.assertEqual(item["name"], "白砍鸡")
        self.assertNotEqual(item["name"], "白切鸡")

    def test_one_jin_half_variant_is_preserved_in_name_and_dedup_key(self):
        item = self.extract("避风塘大肉蟹一斤半567")["candidates"][0]
        self.assertEqual(item["name"], "避风塘大肉蟹（一斤半）")
        self.assertEqual(item["baseName"], "避风塘大肉蟹")
        self.assertEqual(item["variant"], "一斤半")
        self.assertEqual(item["price"], 567)
        self.assertEqual(analyzer.dish_variant(item["name"]), ("避风塘大肉蟹", "一斤半"))
        self.assertNotEqual(analyzer.dish_dedup_key(item["name"]), analyzer.dish_dedup_key("避风塘大肉蟹（一斤）"))

    def test_truncated_name_fails_final_self_check(self):
        item = copy.deepcopy(self.extract("仔姜肉丝30块")["candidates"][0])
        item.update(name="仔姜肉", baseName="仔姜肉")
        accepted, audit = evidence.self_check_candidates([item])
        self.assertEqual(accepted, [])
        self.assertEqual(audit["rejected"][0]["reason"], "name-not-verbatim-in-evidence")

    def test_wrong_price_fails_self_check(self):
        item = copy.deepcopy(self.extract("干煸土豆丝15块")["candidates"][0])
        item["price"] = 45
        self.assertEqual(evidence.self_check_candidates([item])[0], [])

    def test_priced_picture_wins_over_earlier_order_mention(self):
        records = [{"text": "干煸土豆丝", "source": "ocr", "time": 24.0, "image": "early.jpg"},
                   {"text": "干煸土豆丝15块", "source": "ocr", "time": 78.0, "image": "priced-closeup.jpg"}]
        item = evidence.extract_dish_evidence(records)["candidates"][0]
        self.assertEqual(item["name"], "干煸土豆丝")
        self.assertEqual(item["sourceTime"], 78)
        self.assertEqual(item["image"], "priced-closeup.jpg")

    def test_unrelated_cc_track_is_quarantined(self):
        subtitle = {"status": "ok", "cues": [{"start": 0, "end": 76, "text": "我们明天开学了赶作业"}], "warnings": []}
        frames = [{"time": 21, "text": "豆腐煎牛肉48"}, {"time": 60, "text": "仔姜肉丝30块"}]
        checked = evidence.subtitle_alignment(subtitle, frames)
        self.assertEqual(checked["status"], "unverified")
        self.assertFalse(checked["usableForDishes"])

    def test_matching_timed_cc_track_is_allowed(self):
        subtitle = {"status": "ok", "cues": [{"start": 20, "end": 23, "text": "豆腐煎牛肉四十八"}, {"start": 59, "end": 62, "text": "仔姜肉丝三十块"}], "warnings": []}
        frames = [{"time": 21, "text": "豆腐煎牛肉48"}, {"time": 60, "text": "仔姜肉丝30块"}]
        self.assertTrue(evidence.subtitle_alignment(subtitle, frames)["usableForDishes"])

    def test_cc_dish_candidate_requires_exact_full_ocr_name_not_a_substring(self):
        candidate = {"baseName": "溜里脊", "nameEvidenceTime": 143.0}
        frames = [{"source": "ocr", "time": 143.0, "text": "滑溜里脊36"}]
        self.assertFalse(analyzer._subtitle_candidate_has_exact_ocr_name(candidate, frames))
        candidate["baseName"] = "滑溜里脊"
        self.assertTrue(analyzer._subtitle_candidate_has_exact_ocr_name(candidate, frames))

    def test_visual_sources_keep_raw_text_not_asr_dictionary(self):
        result = analyzer.candidates_from_text("", [{"source": "ocr", "time": 60, "text": "仔姜肉丝30块"}], [], [], [], True)
        self.assertEqual(result["candidates"][0]["name"], "仔姜肉丝")

    def test_eating_verb_does_not_become_part_of_name(self):
        self.assertEqual(self.extract("吃豆腐煎牛肉48")["candidates"][0]["name"], "豆腐煎牛肉")

    def test_unpriced_single_ingredient_is_not_a_separate_dish(self):
        self.assertEqual(self.extract("蹄筋")["candidates"], [])

    def test_unpriced_store_fragment_or_menu_list_is_not_dish(self):
        for text in ("波牛肉", "牛排牛肉羹", "好面"):
            self.assertFalse(any(item["reviewTier"] == "candidate" for item in self.extract(text)["candidates"]))

    def test_unpriced_order_mention_does_not_create_a_dish_candidate(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 213.0, "text": "点了一个大菜", "image": "person-shot.jpg"},
        ])
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["filteredMentions"][0]["reason"], "order-only-unpriced-mention")

    def test_repeated_unpriced_store_slogan_is_not_a_dish(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 7.0, "text": "喝酒吃面"},
            {"source": "ocr", "time": 8.0, "text": "喝酒吃面 天津九河居"},
            {"source": "ocr", "time": 12.0, "text": "喝酒吃面"},
        ])
        self.assertEqual(result["candidates"], [])
        self.assertTrue(any(item.get("reason") == "promotional-phrase-not-dish" for item in result["filteredMentions"]))

    def test_generic_unpriced_meat_or_seafood_is_not_a_dish(self):
        for name in ("蟹肉", "马肉"):
            with self.subTest(name=name):
                result = evidence.extract_dish_evidence([
                    {"source": "ocr", "time": 12.0, "text": name},
                    {"source": "ocr", "time": 18.0, "text": name},
                ])
                self.assertEqual(result["candidates"], [])
                self.assertEqual(result["filteredMentions"][0]["reason"], "generic-unpriced-label")

    def test_generic_summary_and_bare_article_are_not_dish_names(self):
        for text in ("个别几个潮汕菜", "一个小包包"):
            with self.subTest(text=text):
                self.assertEqual(self.extract(text)["candidates"], [])
        repeated_summary = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 2.0, "text": "个别几个潮汕菜"},
            {"source": "ocr", "time": 2.5, "text": "个别几个潮汕菜"},
            {"source": "ocr", "time": 278.0, "text": "个别几个潮汕菜"},
            {"source": "ocr", "time": 278.5, "text": "个别几个潮汕菜"},
        ])
        self.assertEqual(repeated_summary["candidates"], [])
        repeated_generic = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 266.0, "text": "一个小包包"},
            {"source": "ocr", "time": 266.5, "text": "一个小包包"},
        ])
        self.assertEqual(repeated_generic["candidates"], [])
        item = evidence.observation({"source": "ocr", "time": 20, "text": "个九转大肠"})
        self.assertEqual(item["name"], "九转大肠")

    def test_unpriced_name_repeated_in_different_caption_phrases_is_retained(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 17.5, "text": "一个九转大肠"},
            {"source": "ocr", "time": 18.5, "text": "一个九转大肠"},
            {"source": "ocr", "time": 26.0, "text": "个九转大肠"},
            {"source": "ocr", "time": 163.5, "text": "九转大肠"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["name"], "九转大肠")

    def test_discussion_particle_does_not_become_part_of_dish_name(self):
        self.assertEqual(self.extract("九转大肠也二三百块钱呢")["candidates"], [])

    def test_leading_one_ocr_variant_merges_to_a_verbatim_shorter_name(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 62.5, "text": "一大白菜炒虾268"},
            {"source": "ocr", "time": 63.0, "text": "一大白菜炒虾268"},
            {"source": "ocr", "time": 63.5, "text": "一大白菜炒虾268"},
            {"source": "ocr", "time": 64.0, "text": "一大白菜炒虾268"},
            {"source": "ocr", "time": 64.5, "text": "一大白菜炒虾268"},
            {"source": "ocr", "time": 64.5, "text": "大白菜炒虾268"},
            {"source": "ocr", "time": 65.0, "text": "大白菜炒虾268"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        item = result["candidates"][0]
        self.assertEqual(item["name"], "大白菜炒虾")
        self.assertEqual(item["price"], 268)
        self.assertIn("一大白菜炒虾268", item["evidence"])
        self.assertEqual(item["ocrNameAlternatives"][0]["name"], "一大白菜炒虾")

    def test_compact_full_names_and_size_prices_are_not_lost_to_suffix_rules(self):
        cases = [("海参过油肉68/中例", "海参过油肉", 68, "中例"),
                 ("纯羊杂37/中例", "纯羊杂", 37, "中例"),
                 ("炸虾大开背138", "炸虾大开背", 138, "元"),
                 ("抓炒里脊58", "抓炒里脊", 58, "元"),
                 ("糖醋排骨40", "糖醋排骨", 40, "元"),
                 ("鲜贝炒蛋50", "鲜贝炒蛋", 50, "元")]
        for text, name, price, unit in cases:
            with self.subTest(text=text):
                item = self.extract(text)["candidates"][0]
                self.assertEqual(item["name"], name)
                self.assertEqual(item["price"], price)
                self.assertEqual(item["priceUnit"], unit)

    def test_price_without_food_like_name_is_rejected(self):
        for text in ("作品16", "真探三", "顾客说作品16元"):
            with self.subTest(text=text):
                self.assertEqual(self.extract(text)["candidates"], [])
        item = self.extract("炸虾大开背138")["candidates"][0]
        self.assertEqual(item["name"], "炸虾大开背")

    def test_nearby_truncated_ocr_name_merges_only_to_verbatim_longer_name(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 119.0, "text": "醋蒸鸡卤31", "image": "long.jpg"},
            {"source": "ocr", "time": 120.0, "text": "醋蒸鸡31", "image": "short.jpg"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["name"], "醋蒸鸡卤")
        self.assertIn("醋蒸鸡31", result["candidates"][0]["evidence"])
        self.assertEqual(result["candidateAudit"]["mergedDuplicates"], 1)

    def test_single_frame_one_character_ocr_slip_merges_only_with_strong_consensus(self):
        records = [
            {"source": "ocr", "time": 103.0, "text": "这个叫白砍鸡48块"},
            {"source": "ocr", "time": 103.5, "text": "这个叫白砍鸡48块"},
            {"source": "ocr", "time": 104.0, "text": "这个叫白砍鸡48块"},
            {"source": "ocr", "time": 104.5, "text": "这个叫白砍鸡48块"},
            {"source": "ocr", "time": 103.267, "text": "这个叫百砍鸡48块"},
        ]
        result = evidence.extract_dish_evidence(records)
        self.assertEqual(len(result["candidates"]), 1)
        item = result["candidates"][0]
        self.assertEqual(item["name"], "白砍鸡")
        self.assertIn("白砍鸡", item["nameEvidence"])
        self.assertIn("这个叫百砍鸡48块", item["evidence"])
        self.assertEqual(item["ocrNameAlternatives"], [{
            "name": "百砍鸡", "count": 1, "primaryCount": 4, "evidence": ["这个叫百砍鸡48块"],
        }])
        self.assertEqual(result["candidateAudit"]["mergedOcrNameVariants"], 1)

    def test_one_character_dish_names_stay_separate_without_three_to_one_evidence(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "这个叫白砍鸡48块"},
            {"source": "ocr", "time": 10.5, "text": "这个叫百砍鸡48块"},
        ])
        self.assertEqual({item["baseName"] for item in result["candidates"]}, {"白砍鸡", "百砍鸡"})
        self.assertEqual(result["candidateAudit"]["mergedOcrNameVariants"], 0)

    def test_same_selected_frames_with_ambiguous_ocr_spelling_become_one_manual_review_card(self):
        records = [
            {"source": "ocr", "time": 181.0, "text": "老奶洋芋炒筒蒿29", "image": "frame-181.jpg"},
            {"source": "ocr", "time": 181.5, "text": "老奶洋芋炒筒蒿29", "image": "frame-1815.jpg"},
            {"source": "ocr", "time": 181.75, "text": "老奶洋芋炒筒蒿29", "image": "frame-18175.jpg"},
            {"source": "ocr", "time": 182.0, "text": "老奶洋芋炒茴蒿29", "image": "frame-182.jpg"},
            {"source": "ocr", "time": 182.25, "text": "老奶洋芋炒筒蒿29", "image": "frame-18225.jpg"},
            {"source": "ocr", "time": 182.5, "text": "老奶洋芋炒筒蒿29", "image": "frame-1825.jpg"},
            {"source": "ocr", "time": 182.75, "text": "老奶洋芋炒茴蒿29", "image": "frame-18275.jpg"},
            {"source": "ocr", "time": 183.0, "text": "老奶洋芋炒筒蒿29", "image": "frame-183.jpg"},
        ]
        candidates = evidence.extract_dish_evidence(records)["candidates"]
        shared_images = [{"image": "caption-frame-1.jpg"}, {"image": "caption-frame-2.jpg"}]
        for item in candidates:
            item["imageCandidates"] = list(shared_images)

        candidates, conflicts = evidence.merge_ambiguous_ocr_name_variants(candidates)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(conflicts, 1)
        item = candidates[0]
        self.assertTrue(item["ocrNameConflict"])
        self.assertFalse(item["autoSelectable"])
        self.assertEqual(item["price"], 29)
        self.assertEqual(item["ocrNameAlternatives"][0]["name"], "老奶洋芋炒茴蒿")
        self.assertEqual(len(item["imageCandidates"]), 2)
        self.assertEqual(len(item["observations"]), 8)

    def test_nearby_ocr_name_variants_without_shared_selected_frames_stay_separate(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 20.0, "text": "白砍鸡48块", "image": "white.jpg"},
            {"source": "ocr", "time": 20.5, "text": "百砍鸡48块", "image": "hundred.jpg"},
        ])
        self.assertEqual(evidence.merge_ambiguous_ocr_name_variants(result["candidates"])[1], 0)

    def test_aligned_bilibili_name_wins_over_unique_nearby_ocr_spelling(self):
        candidates = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 9.0, "text": "招牌凤维鸡", "image": "frame-1.jpg"},
            {"source": "ocr", "time": 9.5, "text": "招牌凤维鸡", "image": "frame-2.jpg"},
            {"source": "ocr", "time": 10.0, "text": "招牌凤维鸡", "image": "frame-3.jpg"},
            {"source": "bilibili-subtitle", "time": 8.83, "end": 11.03, "text": "招牌凤雏鸡半只42"},
        ])["candidates"]

        candidates, reconciled = evidence.reconcile_subtitle_ocr_name_variants(candidates)

        self.assertEqual(reconciled, 1)
        self.assertEqual(len(candidates), 1)
        item = candidates[0]
        self.assertEqual(item["baseName"], "凤雏鸡")
        self.assertEqual(item["price"], 42)
        self.assertEqual(item["variant"], "半只")
        self.assertTrue(item["subtitleOcrMismatch"])
        self.assertFalse(item["autoSelectable"])
        self.assertEqual(item["ocrNameAlternatives"][0]["name"], "凤维鸡")

    def test_repeated_ocr_trims_only_a_leading_subtitle_filler_and_keeps_original_evidence(self):
        candidate = {"baseName": "好香芋蒸排骨", "name": "好香芋蒸排骨", "variant": "", "nameEvidence": "好香芋蒸排骨55", "nameEvidenceTime": 56.4, "sourceTime": 56.4, "price": 55, "evidenceSource": "bilibili-subtitle", "evidence": ["好香芋蒸排骨55"], "observations": [], "imageCandidates": []}
        frames = [{"source": "ocr", "time": 58.0, "text": "香芋蒸排骨", "image": "frame-58.jpg"}, {"source": "ocr", "time": 58.5, "text": "香芋蒸排骨", "image": "frame-585.jpg"}]

        result = analyzer.reconcile_subtitle_name_with_ocr(candidate, frames)

        self.assertEqual(result, "normalized")
        self.assertEqual(candidate["baseName"], "香芋蒸排骨")
        self.assertEqual(candidate["price"], 55)
        self.assertEqual(candidate["nameEvidence"], "好香芋蒸排骨55")
        self.assertTrue(candidate["subtitleNameNormalizedFromOcr"])
        self.assertEqual(len(candidate["imageCandidates"]), 2)

    def test_one_character_subtitle_ocr_mismatch_is_kept_but_requires_review(self):
        candidate = {"baseName": "仔姜肉丝", "name": "仔姜肉丝", "variant": "", "nameEvidence": "仔姜肉丝30", "nameEvidenceTime": 20.0, "sourceTime": 20.0, "price": 30, "evidenceSource": "bilibili-subtitle", "evidence": ["仔姜肉丝30"], "observations": [], "imageCandidates": []}
        frames = [{"source": "ocr", "time": 20.5, "text": "子姜肉丝", "image": "a.jpg"}, {"source": "ocr", "time": 21.0, "text": "子姜肉丝", "image": "b.jpg"}]

        result = analyzer.reconcile_subtitle_name_with_ocr(candidate, frames)

        self.assertEqual(result, "mismatch")
        self.assertEqual(candidate["baseName"], "仔姜肉丝")
        self.assertTrue(candidate["ocrNameConflict"])
        self.assertFalse(candidate["autoSelectable"])
        self.assertEqual(candidate["ocrNameAlternatives"][0]["name"], "子姜肉丝")

    def test_aligned_cc_candidate_without_matching_ocr_is_retained_unselected_for_manual_review(self):
        candidate = {"baseName": "鸡胗", "name": "鸡胗", "nameEvidence": "鸡胗100", "nameEvidenceTime": 50.0, "sourceTime": 50.0, "price": 100, "evidenceSource": "bilibili-subtitle"}
        frames = [{"source": "ocr", "time": 50.5, "text": "鸡肾100", "image": "kidney.jpg"}, {"source": "ocr", "time": 51.0, "text": "鸡肾100", "image": "kidney2.jpg"}]

        result = analyzer.prepare_subtitle_candidate_for_review(candidate, frames)

        self.assertEqual(result, "none")
        self.assertTrue(candidate["subtitleOcrUnconfirmed"])
        self.assertFalse(candidate["autoSelectable"])
        self.assertEqual(candidate["name"], "鸡胗")

    def test_quantity_is_not_mistaken_for_price(self):
        item = self.extract("鱼丸汤4个鱼丸8块钱")["candidates"][0]
        self.assertEqual(item["name"], "鱼丸汤")
        self.assertEqual(item["price"], 8)
        self.assertEqual(item["quantity"], 4)
        self.assertEqual(item["quantityUnit"], "个")

    def test_short_referential_price_joins_one_unique_dish_episode(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 128, "text": "炒米粉", "image": "dish.jpg"},
            {"source": "ocr", "time": 129, "text": "炒米粉", "image": "dish.jpg"},
            {"source": "ocr", "time": 140, "text": "这盘米粉25块", "image": "price.jpg"},
        ])
        item = next(row for row in result["candidates"] if row["name"] == "炒米粉")
        self.assertEqual(item["price"], 25)
        self.assertEqual(item["priceEvidence"], "这盘米粉25块")

    def test_cross_source_referential_caption_uses_unique_full_name_in_same_pass(self):
        result = evidence.extract_dish_evidence([
            {"source": "bilibili-subtitle", "time": 132.33, "end": 135.21, "text": "这个炒米粉真的和温州炒米粉特别特别的"},
            {"source": "ocr", "time": 128.0, "text": "炒米粉", "image": "dish.jpg"},
            {"source": "ocr", "time": 133.0, "text": "这个炒米粉20块", "image": "show.jpg"},
            {"source": "bilibili-subtitle", "time": 139.13, "end": 140.45, "text": "这盘米粉25块"},
        ])
        self.assertEqual([item["name"] for item in result["candidates"]], ["炒米粉"])
        item = result["candidates"][0]
        self.assertIsNone(item["price"])
        self.assertEqual(item["priceStatus"], "conflict")
        self.assertEqual({row["price"] for row in item["priceObservations"]}, {20, 25})
        self.assertIn("bilibili-subtitle", item["evidenceSource"])
        self.assertIn("这盘米粉25块", item["evidence"])
        self.assertEqual(result["candidateAudit"]["mergedCrossSourceReferences"], 1)

    def test_cross_source_short_name_does_not_merge_from_shared_price_or_time(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 139.13, "text": "炒米粉25块", "image": "fried.jpg"},
            {"source": "bilibili-subtitle", "time": 139.13, "end": 140.45, "text": "米粉25块"},
        ])
        self.assertEqual({item["name"] for item in result["candidates"]}, {"炒米粉", "米粉"})

    def test_cross_source_referential_caption_stays_unmerged_when_full_name_is_ambiguous(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 128.0, "text": "这个炒米粉40块", "image": "fried.jpg"},
            {"source": "ocr", "time": 129.0, "text": "这个汤米粉20块", "image": "soup.jpg"},
            {"source": "bilibili-subtitle", "time": 139.13, "end": 140.45, "text": "这盘米粉25块"},
        ])
        self.assertEqual({item["name"] for item in result["candidates"]}, {"炒米粉", "汤米粉", "米粉"})

    def test_cross_source_reference_does_not_cross_an_intervening_dish(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 128.0, "text": "这个炒米粉40块", "image": "fried.jpg"},
            {"source": "ocr", "time": 135.0, "text": "这个鱼丸汤10块", "image": "soup.jpg"},
            {"source": "bilibili-subtitle", "time": 139.13, "end": 140.45, "text": "这盘米粉25块"},
        ])
        self.assertEqual({item["name"] for item in result["candidates"]}, {"炒米粉", "鱼丸汤", "米粉"})

    def test_detached_small_portion_quote_joins_the_unique_nearby_dish(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 49.313, "text": "拌面", "image": "early.jpg"},
            {"source": "ocr", "time": 49.5, "text": "拌面", "image": "dish.jpg"},
            {"source": "ocr", "time": 50.0, "text": "真探唐仁杰 我这小份的4块钱啊"},
            {"source": "ocr", "time": 50.5, "text": "真探唐仁杰 我这小份的4块钱啊"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        item = result["candidates"][0]
        self.assertEqual(item["name"], "拌面（小份）")
        self.assertEqual(item["price"], 4)
        self.assertEqual(item["priceStatus"], "known")
        self.assertEqual(item["nameEvidence"], "拌面")
        self.assertEqual(item["priceEvidence"], "真探唐仁杰 我这小份的4块钱啊")
        self.assertEqual(item["sourceTime"], 49.5)
        self.assertEqual(item["priceTime"], 50.0)
        self.assertEqual(item["priceObservations"], [{
            "price": 4, "evidence": "真探唐仁杰 我这小份的4块钱啊", "time": 50.0, "source": "ocr",
        }])

    def test_detached_portion_quote_does_not_cross_a_newer_dish_label(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "拌面"},
            {"source": "ocr", "time": 12.0, "text": "拌鸭血"},
            {"source": "ocr", "time": 12.5, "text": "我这小份的4块钱啊"},
            {"source": "ocr", "time": 16.0, "text": "拌面"},
        ])
        by_name = {item["baseName"]: item for item in result["candidates"]}
        self.assertEqual(by_name["拌面"]["priceStatus"], "unknown")
        self.assertIsNone(by_name["拌面"]["price"])
        self.assertEqual(by_name["拌鸭血"]["price"], 4)
        self.assertEqual(by_name["拌鸭血"]["variant"], "小份")

    def test_unscoped_one_bowl_price_is_not_attached_to_a_dish(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "拌面"},
            {"source": "ocr", "time": 10.5, "text": "四块钱一碗"},
            {"source": "ocr", "time": 16.0, "text": "拌面"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["priceStatus"], "unknown")
        self.assertIsNone(result["candidates"][0]["price"])

    def test_piece_price_is_scoped_by_an_explicit_per_piece_caption(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 79.5, "text": "金包银论个卖"},
            {"source": "ocr", "time": 80.0, "text": "金包银论个卖"},
            {"source": "ocr", "time": 81.0, "text": "一块钱一个"},
            {"source": "ocr", "time": 101.0, "text": "金包银四块钱一个"},
        ])
        item = next(row for row in result["candidates"] if row["baseName"] == "金包银")
        self.assertEqual(item["priceStatus"], "conflict")
        self.assertIsNone(item["price"])
        self.assertEqual({row["price"] for row in item["priceObservations"]}, {1, 4})

    def test_unscoped_per_piece_price_is_not_attached_without_per_piece_context(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "水晶烧麦"},
            {"source": "ocr", "time": 10.5, "text": "一块钱一个"},
            {"source": "ocr", "time": 16.0, "text": "水晶烧麦"},
        ])
        item = result["candidates"][0]
        self.assertEqual(item["priceStatus"], "unknown")
        self.assertIsNone(item["price"])

    # ---- §0.2.29：菜名行没价、紧邻行是「X块一斤」式报价时补价 ----

    def test_price_then_unit_quote_on_next_line_joins_the_dish(self):
        """用户 2026-11-11 截图发现「隔山肉猪大肠小肚」漏发，就是这一条。"""
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 188.55, "text": "真探唐仁杰 隔山肉猪大肠小肚"},
            {"source": "ocr", "time": 189.05, "text": "真探唐仁杰 隔山肉猪大肠小肚"},
            {"source": "ocr", "time": 190.05, "text": "真探唐仁杰 隔山肉猪大肠小肚"},
            {"source": "ocr", "time": 190.55, "text": "真探唐仁杰 65块一斤"},
            {"source": "ocr", "time": 191.55, "text": "真探唐仁杰 我这是半斤"},
        ])
        item = next(row for row in result["candidates"] if row["baseName"] == "隔山肉猪大肠小肚")
        self.assertEqual(item["priceStatus"], "known")
        self.assertEqual(item["price"], 65)
        self.assertEqual(item["priceUnit"], "元/斤")

    def test_price_then_unit_quote_does_not_cross_a_newer_dish(self):
        """中间出现别的菜名就不能补价（避免跨菜抢价）。"""
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "隔山肉猪大肠小肚"},
            {"source": "ocr", "time": 10.5, "text": "叉烧牛脾炸肉扣肉皮"},
            {"source": "ocr", "time": 11.0, "text": "65块一斤"},
        ])
        item = next(row for row in result["candidates"] if row["baseName"] == "隔山肉猪大肠小肚")
        self.assertEqual(item["priceStatus"], "unknown")
        self.assertIsNone(item["price"])

    def test_price_then_unit_quote_expires_after_1_5_seconds(self):
        """只认紧邻（≤1.5 秒），不认 5 秒——这是与旧 detached quote 的关键区别。"""
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "隔山肉猪大肠小肚"},
            {"source": "ocr", "time": 13.0, "text": "65块一斤"},
        ])
        item = next(row for row in result["candidates"] if row["baseName"] == "隔山肉猪大肠小肚")
        self.assertEqual(item["priceStatus"], "unknown")
        self.assertIsNone(item["price"])

    def test_bare_weight_spec_is_not_read_as_a_price(self):
        """「一两」「半斤」是重量规格，不是报价（松鹤楼 黑珍珠虾蟹双鲜 踩过）。"""
        self.assertIsNone(evidence._strict_unit_price("真探唐仁杰 一两"))
        self.assertIsNone(evidence._strict_unit_price("半斤"))
        self.assertIsNone(evidence._strict_unit_price("一斤"))

    def test_price_then_unit_parses_common_forms(self):
        self.assertEqual(evidence._strict_unit_price("65块一斤")["price"], 65)
        self.assertEqual(evidence._strict_unit_price("65块1斤")["price"], 65)
        self.assertEqual(evidence._strict_unit_price("198元/斤")["price"], 198)
        self.assertEqual(evidence._strict_unit_price("88元一只")["price"], 88)
        self.assertEqual(evidence._strict_unit_price("9块9一只")["price"], 9.9)
        # 盛具/个数不算明确计价单位
        self.assertIsNone(evidence._strict_unit_price("四块钱一碗"))
        self.assertIsNone(evidence._strict_unit_price("一块钱一个"))

    def test_detached_portion_quote_expires_after_five_seconds(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 10.0, "text": "拌面"},
            {"source": "ocr", "time": 15.1, "text": "我这小份的4块钱啊"},
            {"source": "ocr", "time": 16.0, "text": "拌面"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["priceStatus"], "unknown")

    def test_distant_unreferenced_price_does_not_attach_to_an_earlier_name(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 7.5, "text": "卤卤面"},
            {"source": "ocr", "time": 16.5, "text": "17元"},
        ])
        self.assertIsNone(result["candidates"][0]["price"])
        self.assertFalse(result["candidates"][0]["autoSelectable"])

    def test_chinese_number_zeroes_and_half_yuan_parse_exactly(self):
        self.assertEqual(evidence.number_value("一百零二"), 102)
        self.assertEqual(evidence.number_value("二百零五"), 205)
        item = self.extract("水晶烧麦六块五") ["candidates"][0]
        self.assertEqual(item["price"], 6.5)

    def test_adjacent_repeated_unpriced_caption_is_not_treated_as_independent_evidence(self):
        records = [{"source": "ocr", "time": 10, "text": "炒米粉"}, {"source": "ocr", "time": 11, "text": "炒米粉"}]
        result = evidence.extract_dish_evidence(records)
        self.assertEqual(result["candidates"][0]["reviewTier"], "clue")
        self.assertFalse(result["candidates"][0]["autoSelectable"])

    def test_real_mid_video_quotes_survive_connectors_and_continuing_text(self):
        for text, name in (("十香醉排骨也是38块钱", "十香醉排骨"), ("椒盐鱿鱼也是38", "椒盐鱿鱼"), ("酒糟爆小肠38青红酒的酒糟", "酒糟爆小肠")):
            item = self.extract(text)["candidates"][0]
            self.assertEqual((item["name"], item["price"]), (name, 38))
            a, b = item["nameSpan"]
            self.assertEqual(text[a:b], name)

    def test_brief_unpriced_real_labels_are_unselected_clues(self):
        for name in ("陈皮牛肉", "白鹭鸭炖翅", "秃黄油捞饭"):
            item = self.extract(name)["candidates"][0]
            self.assertEqual(item["reviewTier"], "clue")
            self.assertIsNone(item["price"])
            self.assertFalse(item["autoSelectable"])
        self.assertEqual(self.extract("先尝口汤")["candidates"], [])

    def test_same_row_ocr_keeps_provenance_and_does_not_join_other_rows(self):
        from video_analyzer import combine_same_row_ocr
        left = {"text": "陈皮牛肉", "time": 91, "source": "ocr", "image": "a.jpg", "box": [[0,0],[100,0],[100,30],[0,30]], "score": .99}
        right = {**left, "text": "38元", "box": [[110,0],[160,0],[160,30],[110,30]]}
        result = combine_same_row_ocr([left, right])
        self.assertEqual(result[-1]["text"], "陈皮牛肉38元")
        self.assertEqual(len(result[-1]["originalBoxes"]), 2)
        right["image"] = "b.jpg"
        self.assertEqual(len(combine_same_row_ocr([left, right])), 2)

    def test_multiple_explicit_quotes_are_not_silently_chosen(self):
        item = self.extract("陈皮牛肉38元48元")["candidates"][0]
        self.assertEqual(item["priceStatus"], "conflict")
        self.assertIsNone(item["price"])

    def test_unpriced_name_repeated_across_separate_observations_stays_a_candidate(self):
        records = [{"source": "ocr", "time": 10, "text": "炒米粉"}, {"source": "ocr", "time": 16, "text": "炒米粉"}]
        item = evidence.extract_dish_evidence(records)["candidates"][0]
        self.assertEqual(item["priceStatus"], "unknown")
        self.assertIsNone(item["price"])

    def test_explicit_unpriced_dish_introduction_stays_a_candidate(self):
        item = self.extract("这道菜叫仔姜肉丝")["candidates"][0]
        self.assertEqual(item["name"], "仔姜肉丝")
        self.assertEqual(item["priceStatus"], "unknown")

    def test_generic_summary_and_bare_article_are_not_dish_names(self):
        for text in ("个别几个潮汕菜", "一个小包包"):
            with self.subTest(text=text):
                self.assertEqual(self.extract(text)["candidates"], [])
        item = evidence.observation({"source": "ocr", "time": 20, "text": "个九转大肠"})
        self.assertEqual(item["name"], "九转大肠")

    def test_unpriced_name_repeated_across_different_caption_forms_stays_one_candidate(self):
        result = evidence.extract_dish_evidence([
            {"source": "ocr", "time": 17.5, "text": "一个九转大肠"},
            {"source": "ocr", "time": 18.5, "text": "一个九转大肠"},
            {"source": "ocr", "time": 26.0, "text": "个九转大肠"},
            {"source": "ocr", "time": 163.5, "text": "九转大肠"},
        ])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["name"], "九转大肠")

    def test_discussion_particle_does_not_become_part_of_dish_name(self):
        self.assertEqual(self.extract("九转大肠也二三百块钱呢")["candidates"], [])
        self.assertEqual(self.extract("这是啥菜")["candidates"], [])
        for text in ("以武之名排名第二", "以吾之名排名第2"):
            with self.subTest(text=text):
                self.assertEqual(self.extract(text)["candidates"], [])

if __name__ == "__main__":
    unittest.main()
