"""scripts/publish_prompt.py: pushes a file straight to prompt_store.apply(), skips the git step
when there's no .git in reach, and refuses the same way apply() would on a bad change."""
import sys

import pytest

from app import prompt_store
from scripts import publish_prompt


def test_publish_pushes_the_file_live_and_skips_commit_outside_git(tmp_path, monkeypatch, capsys):
    content = prompt_store.get("whatsapp_style") + "\n- a new rule from the file\n"
    path = tmp_path / "whatsapp_style.md"   # tmp_path has no .git ancestor
    path.write_text(content, encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["publish_prompt.py", "whatsapp_style", "--file", str(path), "--by", "tester"])
    publish_prompt.main()

    assert prompt_store.get("whatsapp_style") == content
    out = capsys.readouterr().out
    assert "whatsapp_style is now live at v2" in out
    assert "skipping commit" in out


def test_publish_refuses_a_bad_change_and_leaves_the_live_prompt_alone(tmp_path, monkeypatch):
    path = tmp_path / "whatsapp_style.md"
    path.write_text("way too short", encoding="utf-8")   # drops the must-keep {desk_phone} marker
    monkeypatch.setattr(sys, "argv", ["publish_prompt.py", "whatsapp_style", "--file", str(path)])

    with pytest.raises(SystemExit):
        publish_prompt.main()
    assert "{desk_phone}" not in "way too short"   # sanity: this is genuinely the bad case
    assert prompt_store.live_versions()["whatsapp_style"] == 1   # unchanged
