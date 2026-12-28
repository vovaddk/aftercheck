from __future__ import annotations

import random
from pathlib import Path

from PIL import Image, ImageDraw

from aftercheck import images

SIZE = (320, 480)


class Painter:
    """Draws a page with an advert that differs every time, and whatever a test adds."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.random = random.Random(7)  # noqa: S311
        self.count = 0

    def page(self, *, advert: bool = False, push: int = 0, button: str = "#7a3b12", text: str = "") -> Path:
        image = Image.new("RGB", (SIZE[0], SIZE[1] + push), "white")
        draw = ImageDraw.Draw(image)
        if advert:
            colour = tuple(self.random.randrange(256) for _ in range(3))
            draw.rectangle((200, 40, 300, 100), fill=colour)
        for row in range(6):
            draw.text((20, 150 + push + row * 40), f"Line number {row} of the page", fill="black")
        draw.rectangle((20, 420 + push, 120, 450 + push), fill=button)
        draw.text((20, 60), text, fill="black")
        self.count += 1
        file = self.folder / f"{self.count}.png"
        image.save(file)
        return file

    def pages(self, times: int, **how: object) -> tuple[Path, ...]:
        return tuple(self.page(**how) for _ in range(times))  # type: ignore[arg-type]


def test_equal_pages_are_equal(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    diff = images.compare(paint.pages(3), paint.pages(3))
    assert not diff.significant
    assert diff.changed == diff.threshold == diff.unstable == 0


def test_an_advert_sets_its_own_bar_and_is_not_reported(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    for _ in range(20):
        diff = images.compare(paint.pages(4, advert=True), paint.pages(4, advert=True))
        assert not diff.significant
        assert diff.unstable > 0


def test_a_small_change_is_found_next_to_an_advert(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    diff = images.compare(paint.pages(3, advert=True), paint.pages(3, advert=True, button="#1257c4"))
    assert diff.significant
    region = diff.regions[0]
    assert (region.x, region.y) == (16, 416)


def test_a_few_words_are_found(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    assert images.compare(paint.pages(3), paint.pages(3, text="Closed today")).significant


def test_a_still_part_that_never_stands_still_again_is_found(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    for _ in range(10):
        assert images.compare(paint.pages(3), paint.pages(3, advert=True)).significant


def test_a_counter_that_moves_on_is_not_a_change(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    before = tuple(paint.page(text=f"Visitors: {n}") for n in (1187, 1188, 1189))
    after = tuple(paint.page(text=f"Visitors: {n}") for n in (1231, 1232, 1233))
    assert not images.compare(before, after).significant


def test_a_difference_nobody_can_see_is_not_reported(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    assert not images.compare(paint.pages(3), paint.pages(3, button="#7b3c13")).significant


def test_a_pushed_page_is_reported_as_taller_and_not_as_all_new(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    diff = images.compare(paint.pages(3), paint.pages(3, push=60))
    assert diff.height_change == 60
    assert diff.significant
    assert diff.changed < 0.05


def test_height_that_varies_by_itself_is_not_a_change(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    before = tuple(paint.page(push=push) for push in (0, 40, 16, 24))
    after = tuple(paint.page(push=push) for push in (24, 8, 40, 0))
    diff = images.compare(before, after)
    assert diff.height_change == 0
    assert not diff.significant


def test_a_change_seen_on_one_load_only_is_not_enough(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    after = (*paint.pages(2, button="#1257c4"), paint.page())
    assert not images.compare(paint.pages(3), after).significant


def test_differ(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    assert not images.differ(paint.pages(3))
    assert images.differ(paint.pages(3, advert=True))
    assert images.differ((paint.page(), paint.page(push=8)))


def test_closest_ignores_the_noisy_pair(tmp_path: Path) -> None:
    paint = Painter(tmp_path)
    plain = paint.page()
    assert images.closest((paint.page(advert=True), plain), (paint.page(advert=True), plain)) == (
        plain,
        plain,
    )
