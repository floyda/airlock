"""The browser tests find a Chromium that Playwright downloaded, and never pass for want of one."""
import pytest

import chromium

MAC = "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"


def program(folder, name):
    path = folder / name
    path.parent.mkdir(parents=True)
    path.write_text("")
    return str(path)


def test_a_chromium_playwright_downloaded_on_a_mac_is_found_the_newest_build_first(tmp_path):
    caches = tmp_path / "Library" / "Caches" / "ms-playwright"
    program(caches, f"chromium-999/{MAC}")
    program(caches, "chromium_headless_shell-1300/chrome-headless-shell-mac-arm64/chrome-headless-shell")
    newest = program(caches, f"chromium-1243/{MAC}")
    found, looked = chromium.look(tmp_path, {}, "/nowhere/chrome", "darwin")
    assert found == newest and looked == ["/nowhere/chrome", f"{caches}/chromium*"]


def test_a_chromium_playwright_downloaded_on_linux_or_to_a_folder_of_its_own_is_found(tmp_path):
    shell = program(tmp_path / ".cache" / "ms-playwright",
                    "chromium_headless_shell-1243/chrome-headless-shell-linux64/chrome-headless-shell")
    assert chromium.look(tmp_path, {}, "/nowhere/chrome", "linux")[0] == shell
    named = program(tmp_path / "elsewhere", "chromium-1/chrome-linux/chrome")
    assert chromium.look(tmp_path, {"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "elsewhere")}, "/nowhere/chrome",
                         "linux")[0] == named


def test_the_chromium_named_by_the_owner_is_the_only_one_looked_for(tmp_path):
    own = program(tmp_path, "own/chrome")
    assert chromium.look(tmp_path, {"AIRLOCK_CHROMIUM": own}, "/nowhere/chrome")[0] == own
    assert chromium.look(tmp_path, {"AIRLOCK_CHROMIUM": "/gone"}, own) == (None, ["/gone (AIRLOCK_CHROMIUM)"])


def test_with_no_chromium_the_browser_tests_fail_when_asked_for_by_name_and_are_skipped_otherwise():
    for asked in ("browser", "(browser)", "browser or git", "not sandbox and browser"):
        with pytest.raises(pytest.fail.Exception, match="looked in"):
            chromium.missing(asked, "looked in ...")
    for other in ("", "not browser", "not sandbox and not browser", "git"):
        with pytest.raises(pytest.skip.Exception):
            chromium.missing(other, "looked in ...")
