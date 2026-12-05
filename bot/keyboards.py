from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from ai.question_validate import TWO_COL_MAX
from db.models import Story

BACKGROUND_LABEL = "Background"
PRESET_BUTTONS = 3
MAX_BACKGROUND_STORIES = 8


def index_keyboard(stories: list[Story]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for i, story in enumerate(stories, 1):
        row.append(
            InlineKeyboardButton(str(i), callback_data=f"full:{story.id}")
        )
        if len(row) == 5:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def followup_keyboard(
    story_id: int,
    buttons: list[dict[str, str]],
    *,
    show_background: bool = True,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    pending: list[InlineKeyboardButton] = []
    for idx, btn in enumerate(buttons[:PRESET_BUTTONS]):
        label = btn["label"]
        pending.append(
            InlineKeyboardButton(
                label,
                callback_data=f"ask:{story_id}:{idx}",
            )
        )
        if len(label) > TWO_COL_MAX:
            rows.append(pending)
            pending = []
        elif len(pending) == 2:
            rows.append(pending)
            pending = []
    if pending:
        rows.append(pending)
    if show_background:
        rows.append(
            [
                InlineKeyboardButton(
                    BACKGROUND_LABEL, callback_data=f"bg:{story_id}"
                )
            ]
        )
    return InlineKeyboardMarkup(rows)


def background_keyboard(stories: list[Story]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for i, story in enumerate(stories[:MAX_BACKGROUND_STORIES], 1):
        row.append(
            InlineKeyboardButton(str(i), callback_data=f"full:{story.id}")
        )
        if len(row) == 5:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(rows)