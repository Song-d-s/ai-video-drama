import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "validate_and_export.py"

spec = importlib.util.spec_from_file_location("validate_and_export", SCRIPT)
validate_and_export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate_and_export)

CJK_2 = "\u4f60\u597d"
CJK_30 = "\u5b57" * 30
VALID_TWO = f"<d>[Chinese] {CJK_2}</d>"
MALFORMED_NO_CLOSE = f"<d>[Chinese] {CJK_30}"
MALFORMED_NO_LANG = f"<d>{CJK_30}</d>"


def make_prompt(*dialogue_blocks):
    body = "\n".join(dialogue_blocks)
    return (
        "integrated_multimodal_description:\n"
        "[Shot 1] A quiet room.\n"
        f"{body}\n"
        "overall_soundscape:\nRoom tone only.\n"
        "non_diegetic_music:\nNone."
    )


def make_project(*prompts):
    return {
        "project_name": "test",
        "project_slug": "test",
        "style_prefix": "test",
        "video_config": {
            "fps": 24,
            "video_frames": 124,
            "width": 864,
            "height": 480,
        },
        "characters": [{"code": "S1"}],
        "shots": [
            {
                "id": f"shot_{i}",
                "episode": 1,
                "shot_index": i,
                "title": "test shot",
                "scene_id": "scene_1",
                "seed": i,
                "use_prev_last_frame": False,
                "prompt": prompt,
            }
            for i, prompt in enumerate(prompts, start=1)
        ],
    }


class MalformedDialogueTest(unittest.TestCase):
    def test_malformed_block_alone_is_rejected(self):
        for block in (MALFORMED_NO_CLOSE, MALFORMED_NO_LANG):
            errors, _, _ = validate_and_export.validate_project(
                make_project(make_prompt(block))
            )
            self.assertTrue(errors)

    def test_malformed_block_beside_valid_block_is_rejected(self):
        for malformed in (MALFORMED_NO_CLOSE, MALFORMED_NO_LANG):
            for blocks in ((VALID_TWO, malformed), (malformed, VALID_TWO)):
                errors, _, _ = validate_and_export.validate_project(
                    make_project(make_prompt(*blocks))
                )
                self.assertTrue(errors, blocks)

    def test_valid_multi_block_counting_unchanged(self):
        prompt = make_prompt(VALID_TWO, f"<d>[Chinese] {CJK_2}</d>")
        errors, warnings, rows = validate_and_export.validate_project(
            make_project(prompt)
        )
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(rows[0]["cjk"], 4)

    def test_dialogue_free_shot_unchanged(self):
        errors, warnings, rows = validate_and_export.validate_project(
            make_project(make_prompt())
        )
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(rows[0]["cjk"], 0)

    def test_corrected_block_hits_character_limit(self):
        prompt = make_prompt(VALID_TWO, f"<d>[Chinese] {CJK_30}</d>")
        errors, _, _ = validate_and_export.validate_project(make_project(prompt))
        self.assertTrue(errors)

    def test_main_skips_markdown_sync_on_validation_error(self):
        with tempfile.TemporaryDirectory() as td:
            json_path = Path(td) / "episodes.json"
            md_path = Path(td) / "03_\u5206\u955c\u811a\u672c.md"
            data = make_project(make_prompt(VALID_TWO, MALFORMED_NO_CLOSE))
            json_path.write_text(json.dumps(data), encoding="utf-8")
            argv = [str(SCRIPT), str(json_path), "--sync-md"]
            with mock.patch.object(sys, "argv", argv), \
                    redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    validate_and_export.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertFalse(md_path.exists())

    def test_main_syncs_markdown_for_valid_project(self):
        with tempfile.TemporaryDirectory() as td:
            json_path = Path(td) / "episodes.json"
            md_path = Path(td) / "03_\u5206\u955c\u811a\u672c.md"
            json_path.write_text(
                json.dumps(make_project(make_prompt(VALID_TWO))),
                encoding="utf-8",
            )
            argv = [str(SCRIPT), str(json_path), "--sync-md"]
            with mock.patch.object(sys, "argv", argv), \
                    redirect_stdout(io.StringIO()):
                validate_and_export.main()
            self.assertTrue(md_path.is_file())
            self.assertIn("[Shot 1]", md_path.read_text(encoding="utf-8"))


class UsePrevLastFrameValidationTest(unittest.TestCase):
    def test_boolean_values_are_accepted(self):
        for value in (True, False):
            followup = make_prompt()
            if value:
                followup = (
                    "For the target video, at 0.00 seconds into the target video, <Picture 1> "
                    "(from [Shot 1]) is fully referenced.\n" + followup
                )
            project = make_project(make_prompt(), followup)
            project["shots"][1]["use_prev_last_frame"] = value
            errors, _, _ = validate_and_export.validate_project(project)
            self.assertEqual(errors, [])

    def test_non_boolean_values_are_rejected(self):
        for value in ("false", "true", "", 0, 1, None, [], {}):
            project = make_project(make_prompt())
            project["shots"][0]["use_prev_last_frame"] = value
            errors, _, _ = validate_and_export.validate_project(project)
            self.assertTrue(
                any("shot_1" in e and "use_prev_last_frame" in e for e in errors),
                (value, errors),
            )

    def test_omitted_field_still_reports_missing_required_key(self):
        project = make_project(make_prompt())
        del project["shots"][0]["use_prev_last_frame"]
        errors, _, _ = validate_and_export.validate_project(project)
        self.assertTrue(
            any("use_prev_last_frame" in e and "缺少必填字段" in e for e in errors),
            errors,
        )


class StoryboardEpisodeDisplayTest(unittest.TestCase):
    def _parse_overview_table(self, md: str):
        lines = md.splitlines()
        header_idx = next(i for i, line in enumerate(lines) if line.startswith("| 镜头 ID |"))
        header = [cell.strip() for cell in lines[header_idx].strip("|").split("|")]
        sep = [cell.strip() for cell in lines[header_idx + 1].strip("|").split("|")]
        rows = []
        for line in lines[header_idx + 2 :]:
            if not line.startswith("|"):
                break
            rows.append([cell.strip() for cell in line.strip("|").split("|")])
        return header, sep, rows

    def _make_shots_project(self, specs):
        shots = []
        for idx, (sid, ep, title, scene_id, seed) in enumerate(specs, start=1):
            shots.append({
                "id": sid,
                "episode": ep,
                "shot_index": idx,
                "title": title,
                "scene_id": scene_id,
                "seed": seed,
                "use_prev_last_frame": False,
                "prompt": make_prompt(VALID_TWO),
            })
        return {
            "project_name": "ep-test",
            "project_slug": "ep-test",
            "style_prefix": "test",
            "video_config": {
                "fps": 24,
                "video_frames": 124,
                "width": 864,
                "height": 480,
            },
            "characters": [{"code": "S1"}],
            "shots": shots,
        }

    def test_single_episode_overview_and_detail(self):
        data = self._make_shots_project([("s1", 1, "Intro", "sc_a", 101)])
        md = validate_and_export.render_storyboard_md(data)
        header, sep, rows = self._parse_overview_table(md)
        self.assertEqual(len(header), 8)
        self.assertEqual(len(sep), 8)
        self.assertEqual(header[1], "集数")
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]), 8)
        self.assertEqual(rows[0][0], "`s1`")
        self.assertEqual(rows[0][1], "`1`")
        self.assertEqual(rows[0][2], "Intro")
        self.assertEqual(rows[0][3], "`sc_a`")
        self.assertIn("- **集数**：`1` ｜ **场景**：`sc_a` ｜", md)

    def test_multiple_episodes_interleaved_and_two_digit_preserve_order(self):
        specs = [
            ("ep02_a", 2, "Second ep open", "sc_b", 201),
            ("ep01_a", 1, "First ep open", "sc_a", 101),
            ("ep12_a", 12, "Twelfth ep open", "sc_c", 1201),
            ("ep02_b", 2, "Second ep close", "sc_b", 202),
            ("ep10_a", 10, "Tenth ep open", "sc_d", 1001),
        ]
        data = self._make_shots_project(specs)
        md = validate_and_export.render_storyboard_md(data)
        header, sep, rows = self._parse_overview_table(md)
        self.assertEqual(len(header), 8)
        self.assertEqual(len(sep), 8)
        self.assertEqual([r[0] for r in rows], [f"`{s[0]}`" for s in specs])
        self.assertEqual([r[1] for r in rows], [f"`{s[1]}`" for s in specs])
        self.assertEqual([r[2] for r in rows], [s[2] for s in specs])
        self.assertEqual([r[3] for r in rows], [f"`{s[3]}`" for s in specs])

        detail_positions = []
        for sid, ep, title, scene_id, seed in specs:
            heading = f"## {sid}｜{title}"
            pos = md.index(heading)
            detail_positions.append(pos)
            self.assertIn(f"- **集数**：`{ep}` ｜ **场景**：`{scene_id}` ｜", md[pos:])
            self.assertIn(f"｜ **Seed**：`{seed}`", md[pos:])
        self.assertEqual(detail_positions, sorted(detail_positions))


if __name__ == "__main__":
    unittest.main()
