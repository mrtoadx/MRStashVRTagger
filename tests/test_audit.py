"""Audit rule tests. Run from the repo root: python3 -m unittest discover -s tests"""
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import MRStashVRTagger as tagger  # noqa: E402

VR = {"id": "1", "name": "Virtual Reality"}
IGNORE = {"id": "2", "name": "VR Tagger: Ignore"}


def tag(name, tid="9"):
    return {"id": tid, "name": name}


def scene(sid, w, h, *tags):
    return {"id": sid, "title": f"s{sid}", "paths": {"screenshot": None},
            "tags": list(tags), "files": [{"width": w, "height": h, "duration": 1}]}


def entry_for(s, threshold=1.9):
    f = s["files"][0]
    has_vr = any(t["name"] == "Virtual Reality" for t in s["tags"])
    return tagger.audit_entry(s, f["width"], f["height"], has_vr, threshold)


class FormatTagTests(unittest.TestCase):
    def test_normalize_matches_mrstash(self):
        for spelling in ["VR360TB", "vr360tb", "VR 360 TB", "vr-360_tb", "VR_360-TB"]:
            self.assertEqual(tagger.format_tag_of([tag(spelling)]), (True, "VR360TB"), spelling)
        self.assertEqual(tagger.format_tag_of([tag("3d sbs full")]), (False, "3D-SBS-Full"))
        self.assertEqual(tagger.format_tag_of([tag("3DSBSHalf")]), (False, "3D-SBS-Half"))

    def test_every_vr_and_flat_tag(self):
        for name in ["VR180", "VR180TB", "VR180Fisheye", "VR360", "VR360TB", "VR360Mono"]:
            self.assertEqual(tagger.format_tag_of([tag(name)]), (True, name))
        for name in ["3D-SBS-Half", "3D-SBS-Full", "Flat"]:
            self.assertEqual(tagger.format_tag_of([tag(name)]), (False, name))

    def test_not_format_tags(self):
        for name in ["Virtual Reality", "VR", "180", "360", "3D", "SBS", "VR360TBX", ""]:
            self.assertEqual(tagger.format_tag_of([tag(name)]), (None, None), name)
        self.assertEqual(tagger.format_tag_of([]), (None, None))
        self.assertEqual(tagger.format_tag_of(None), (None, None))

    def test_vr_wins_over_flat_like_mrstash(self):
        self.assertEqual(tagger.format_tag_of([tag("Flat"), tag("VR180")]), (True, "VR180"))

    def test_names_match_mrstash_source(self):
        cs = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "../../MRStash/Assets/Scripts/Stash/SceneDisplayTags.cs")
        if not os.path.exists(cs):
            self.skipTest("MRStash checkout not next to this repo")
        with open(cs, encoding="utf-8") as fp:
            src = fp.read()
        body = src[src.index("Map =") : src.index("};", src.index("Map ="))]
        names = re.findall(r'DisplayMode\.\w+,\s*"([^"]+)"', body)
        self.assertEqual(names, tagger.VR_FORMAT_TAGS + tagger.FLAT_FORMAT_TAGS)


class AuditEntryTests(unittest.TestCase):
    def test_tb360_square_with_vr_tag_is_fine(self):
        # the bug: 4096x4096 VR360TB tagged Virtual Reality was listed "remove"
        self.assertIsNone(entry_for(scene("1", 4096, 4096, VR, tag("VR360TB"))))

    def test_tb360_square_without_vr_tag_is_add(self):
        e = entry_for(scene("1", 4096, 4096, tag("vr 360 tb")))
        self.assertEqual(e["action"], "add")
        self.assertEqual(e["format_tag"], "VR360TB")
        self.assertEqual(e["ratio"], 1.0)

    def test_vr180_tb_square(self):
        self.assertIsNone(entry_for(scene("1", 4000, 4000, VR, tag("VR180TB"))))

    def test_full_sbs_flat_3d_is_not_add(self):
        # related false "add": 3840x1080 (3.56) tagged 3D-SBS-Full
        self.assertIsNone(entry_for(scene("1", 3840, 1080, tag("3D-SBS-Full"))))

    def test_flat_format_tag_with_vr_tag_is_remove(self):
        e = entry_for(scene("1", 3840, 1080, VR, tag("3D-SBS-Full")))
        self.assertEqual(e["action"], "remove")
        self.assertEqual(e["format_tag"], "3D-SBS-Full")

    def test_aspect_rule_without_format_tag_unchanged(self):
        self.assertIsNone(entry_for(scene("1", 5760, 2880, VR)))
        self.assertEqual(entry_for(scene("1", 5760, 2880))["action"], "add")
        self.assertEqual(entry_for(scene("1", 4096, 4096, VR))["action"], "remove")
        self.assertIsNone(entry_for(scene("1", 1920, 1080)))
        self.assertNotIn("format_tag", entry_for(scene("1", 5760, 2880)))

    def test_threshold_still_applies_without_format_tag(self):
        self.assertIsNone(entry_for(scene("1", 3840, 1080), threshold=4.0))


class AuditTaskTests(unittest.TestCase):
    """task_audit_vr_tags end to end against a fake GraphQL."""

    def run_audit(self, scenes):
        def fake_query(url, apikey, query, variables=None):
            if "findTags" in query:
                return {"data": {"findTags": {"tags": [VR]}}}
            if "findScenes" in query:
                page = variables["page"]
                return {"data": {"findScenes": {"count": len(scenes),
                                                "scenes": scenes if page == 1 else []}}}
            raise AssertionError(query)

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(tagger, "graphql_query", fake_query), \
                mock.patch.object(tagger, "ASSETS_DIR", d), \
                mock.patch.object(sys, "stderr", io.StringIO()):
            tagger.task_audit_vr_tags("http://x/graphql", "", {})
            with open(os.path.join(d, "audit.json")) as fp:
                return json.load(fp)

    def test_audit(self):
        out = self.run_audit([
            scene("1", 4096, 4096, VR, tag("VR360TB")),      # fine now
            scene("2", 5760, 2880, VR, tag("VR360Mono")),    # fine
            scene("3", 5760, 2880),                          # add (aspect)
            scene("4", 3840, 1080, tag("3D-SBS-Full")),      # fine (flat 3D)
            scene("5", 4096, 4096, VR),                      # remove (aspect, no format tag)
            scene("6", 4096, 4096, tag("VR180TB")),          # add (format tag)
            scene("7", 4096, 4096, VR, IGNORE),              # ignored
        ])
        self.assertEqual([e["id"] for e in out["needs_add"]], ["3", "6"])
        self.assertEqual([e["id"] for e in out["needs_remove"]], ["5"])
        self.assertEqual(out["ignored_count"], 1)
        self.assertEqual(out["needs_add"][1]["format_tag"], "VR180TB")


if __name__ == "__main__":
    unittest.main()
