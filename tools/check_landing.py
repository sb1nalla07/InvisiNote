"""Optional visual smoke test. Requires Playwright with a local Chromium browser."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    src = (Path(__file__).resolve().parents[1] / "landing/index.html").as_uri()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM_PATH") or None,
            args=["--no-zygote", "--disable-gpu"],
        )
        page = browser.new_page()
        page.set_default_timeout(5000)
        issues = []
        page.on("pageerror", lambda e: issues.append(str(e)))
        page.on("request", lambda r: issues.append(r.url) if r.url.startswith("http") else None)
        url = "https://t.me/invisinote_bot"
        for w, h in [(1440, 930), (1024, 900), (768, 1000), (390, 844), (320, 680)]:
            page.set_viewport_size({"width": w, "height": h})
            page.goto(src)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), w
            assert page.locator(".cta").get_attribute("href") == url
            for i, s in [(1, "две идеи"), (2, "один проект"), (0, "заголовок")]:
                page.locator("[data-case]").nth(i).click()
                assert s in page.locator("#step").inner_text()
            page.locator('footer a[href="#data"]').click()
            page.locator("#data p").first.wait_for()
            page.locator("#beta summary").click()
            page.locator("a.beta").click()
            page.locator(".bot").wait_for()
        for source in ("test", "productradar", "university", "telegram", "unknown&extra=123"):
            page.goto(src + "?utm_source=" + source)
            expected = url if source.startswith("unknown") else url + "?start=" + source
            for link in (".cta", ".bot"):
                assert page.locator(link).get_attribute("href") == expected
        duration = page.locator("video").evaluate(
            "async v=>{v.muted=true;await v.play();return v.duration}"
        )
        assert 30 <= duration <= 60
        assert not issues, issues
        browser.close()
        print("5 viewport sizes, 3 examples, FAQ, links, video, no external requests — OK")


if __name__ == "__main__":
    main()
