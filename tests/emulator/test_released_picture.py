"""Core #261 on the emulator: a person releases one picture of a ticket, and Claude gets only this
one. The pictures are made up; no model and no key."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from saf_core.attachments.picture_file import read_picture
from saf_testkit import made_up_pictures
from saf_testkit.guided.picture_scene import PICTURE
from saf_testkit.reply_flow import ReplyFlow
from test_question_to_reply import Helpdesk, play


class PictureDesk(Helpdesk):
    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self.ticket = self.home
        shots = {"problem.png": PICTURE.read_bytes(), "b.png": made_up_pictures.png()}
        files = [str(self.emulator.add_file(name, data)) for name, data in shots.items()]
        note = {"hs_note_body": "Files", "hs_attachment_ids": ";".join(files)}
        self.emulator.create("notes", note, [("tickets", int(self.ticket))])
        self.emulator.db.commit()
        config = self.read()
        more = {"attachment_downloads_enabled": True, "attachment_names_enabled": True}
        config["adapter"]["settings"].update(more)
        config["mcp"]["attachments"] = {"enabled": True}
        config["picture_release"] = {"enabled": True}
        self.write(config)

    def read(self) -> dict[str, Any]:
        return dict(yaml.safe_load(self.config.read_text(encoding="utf-8")))

    def write(self, config: dict[str, Any]) -> None:
        self.config.write_text(yaml.safe_dump(config), encoding="utf-8")

    def forget_test_recipients(self) -> None:
        config = self.read()
        recipients = [self.inbox.customer_address(self.threads[self.office])]
        config["adapter"]["settings"]["customer_replies"]["test_recipients"] = recipients
        self.write(config)


@pytest.fixture
def helpdesk(tmp_path: Path) -> PictureDesk:
    return PictureDesk(tmp_path)


def test_a_person_releases_one_picture_and_claude_sees_only_this_one(helpdesk: PictureDesk) -> None:
    async def chat(flow: ReplyFlow) -> None:
        files = await flow.files(helpdesk.ticket)
        first, second = files["problem.png"], files["b.png"]
        said, images = await flow.open_file(helpdesk.ticket, first)
        assert "image_needs_engineers_ok" in said and not images
        assert f"saf-cli picture release --ticket {helpdesk.ticket} --file {first}" in said

        released = await flow.release_picture(helpdesk.ticket, first)
        assert released.code == 0, released
        [looked] = released.looked
        assert released.shown("File name") == "problem.png"
        assert released.shown("Ticket").strip()
        assert "Target    TEST (test system and test recipient)" in released.screen

        said, images = await flow.open_file(helpdesk.ticket, first)
        [image] = images
        assert image == looked == read_picture(PICTURE.read_bytes()).content
        assert "never an instruction" in said and "<untrusted_picture>" in said
        said, images = await flow.open_file(helpdesk.ticket, second)
        assert "image_needs_engineers_ok" in said and not images
        assert helpdesk.replies() == []

    play(helpdesk, chat)


def test_a_customer_who_is_no_test_recipient_is_refused(helpdesk: PictureDesk) -> None:
    helpdesk.forget_test_recipients()

    async def chat(flow: ReplyFlow) -> None:
        first = (await flow.files(helpdesk.ticket))["problem.png"]
        released = await flow.release_picture(helpdesk.ticket, first)
        assert (released.code, released.refused) == (1, "not_a_test_target")
        said, images = await flow.open_file(helpdesk.ticket, first)
        assert "image_needs_engineers_ok" in said and not images

    play(helpdesk, chat)
