"""Actual Chromium against an isolated built release and real local HTTP/SQLite."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import sync_playwright, expect
from tumblrkit.appserve import AppServer, build_release
from tumblrkit.assistant import Assistant

def main():
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        home=root/"home"
        home.mkdir()
        (home/".config"/"tgtumbler"/"tumblr-oauth").mkdir(parents=True,mode=0o700)
        with patch.dict(os.environ, {"HOME":str(home), "PLAYWRIGHT_BROWSERS_PATH":os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(Path.home()/".cache/ms-playwright")}):
            release=build_release(Path("app"),root/"dist",os.environ.get("GITHUB_SHA","a"*40))
            token="isolated-browser-test-only"
            with AppServer(release,token,assistant=Assistant(providers=[])) as server:
                base=f"http://127.0.0.1:{server.port}"
                with sync_playwright() as pw:
                    browser=pw.chromium.launch()
                    page=browser.new_page(viewport={"width":1280,"height":900})
                    errors=[]
                    page.on("pageerror",lambda error:errors.append(str(error)))
                    # Do not contact external sites even if future UI adds links.
                    page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(base+"/") else route.abort())
                    page.goto(base+"/login")
                    page.locator("#token").fill(token)
                    page.get_by_role("button",name="ログイン").click()
                    expect(page.locator("#chat-form")).to_be_visible()
                    expect(page.locator("#goal-grid button")).to_have_count(6)
                    page.locator("#instruction").fill("実ブラウザの保存試験")
                    page.locator("#save-draft").click()
                    expect(page.locator("#draft-list")).to_contain_text("実ブラウザの保存試験")
                    page.locator("#draft-list").get_by_role("button",name="プレビュー",exact=True).click()
                    expect(page.locator("#messages")).to_contain_text("実ブラウザの保存試験")
                    assert any(d["text"]=="実ブラウザの保存試験" for d in server.httpd.draft_store.list())
                    with page.expect_response(lambda res: "/library?" in res.url) as lib:
                        page.locator("#show-library").click()
                    assert lib.value.status==200, f"library HTTP {lib.value.status}"
                    assert lib.value.json()["verified"] is True
                    expect(page.locator(".library-panel").first).to_be_visible()
                    page.locator('[data-goal="投稿"]').click()
                    expect(page.locator('[data-goal="投稿"]')).to_have_attribute("aria-pressed","true")
                    page.locator("#clear-goals").click()
                    expect(page.locator('[data-goal="投稿"]')).to_have_attribute("aria-pressed","false")
                    assert not errors, errors
                    browser.close()
    print("CHROMIUM_LOGIN_DRAFT_PREVIEW_LIBRARY_GOALS=PASS")
if __name__=="__main__":
    main()
