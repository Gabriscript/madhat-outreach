"""Run from the project folder: venv\\Scripts\\python test_madhat_outreach.py
Checks of madhat_outreach.py with a fake Chrome: no browser, no Gmail, nothing written outside a temp folder."""

import os
import tempfile
import time
from types import SimpleNamespace

from selenium.common.exceptions import InvalidSessionIdException

import madhat_outreach as m


def use_temp_folder(folder):
    """Archive, log and lists in a temp folder: the real output/ is never touched"""
    m.OUTPUT_PATH = folder + os.sep
    m.DB_PATH = m.OUTPUT_PATH + "outreach.db"
    m.LISTS_PATH = folder
    for name, lines in (("citta.txt", "Roma"), ("categorie.txt", "dentista\nfioraio\nbar")):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(lines + "\n")


def log_text():
    with open(m.OUTPUT_PATH + "automatico.log", encoding="utf-8") as f:
        return f.read()


class FakeChrome:
    """A Maps list of 6 results read to the end; opening a business card finds the browser dead"""
    current_url = "https://www.google.com/maps/search/dentista+Roma"
    page_source = "Hai raggiunto la fine dell'elenco"

    def __init__(self):
        self.closed = False

    def get(self, url):
        if "/maps/place/" in url:
            raise InvalidSessionIdException("invalid session id: session deleted as the browser has closed the connection")

    def find_elements(self, by, selector):
        return [SimpleNamespace(get_attribute=lambda name, i=i: f"https://www.google.com/maps/place/{i}")
                for i in range(6)]

    def execute_script(self, script, *args):
        return None

    def quit(self):
        self.closed = True


def test_dead_browser_leaves_search_to_redo():  # 24/11: Chrome died, the half-read search was marked done
    with tempfile.TemporaryDirectory() as folder:
        use_temp_folder(folder)
        m.CARD_PAUSE = (0, 0)
        try:
            m.scrape_google_maps_query(FakeChrome(), "dentista Roma", "dentista", "Roma")
            raise AssertionError("a dead browser must stop the search")
        except InvalidSessionIdException:
            pass
        db = m.connect_db()
        assert db.execute("SELECT done_at, attempts FROM searches").fetchall() == [(None, 1)]
        db.close()


def test_routine_drafts_even_if_chrome_fails():
    done = []
    with tempfile.TemporaryDirectory() as folder:
        use_temp_folder(folder)

        def broken_chrome(headless=True):
            raise RuntimeError("Chrome non parte")

        m.create_driver = broken_chrome
        m.extract_all_pending_emails = lambda: done.append("estrai")
        m.generate_gmail_drafts = lambda: done.append("bozze")
        m.export_excel = lambda: done.append("excel")
        m.run_daily_routine()
        assert done == ["estrai", "bozze", "excel"]
        assert "Stop ricerche Maps: Chrome non parte" in log_text()


def test_manual_searches_survive_a_chrome_crash():
    """1000 searches from the menu: a Chrome crash reopens Chrome and goes on, a captcha or Ctrl+C stops cleanly,
    the browser is always closed and the menu comes back"""
    real_sleep, time.sleep = time.sleep, lambda seconds: None  # no 15-35 s pauses between searches here
    try:
        for stop in (RuntimeError("Google ha mostrato un captcha"), KeyboardInterrupt()):
            with tempfile.TemporaryDirectory() as folder:
                use_temp_folder(folder)
                drivers, outcomes = [], [InvalidSessionIdException("browser closed"), None, stop]

                def new_driver(headless=True):
                    drivers.append(FakeChrome())
                    return drivers[-1]

                def scrape(driver, *search):
                    outcome = outcomes.pop(0)
                    if outcome:
                        raise outcome

                m.create_driver, m.scrape_google_maps_query = new_driver, scrape
                answers = iter(["1", "A", "1000", "n", "0"])  # queue, 1000 searches, no extraction, exit
                m.input = lambda prompt="": next(answers)
                m.run_menu()
                assert len(drivers) == 2 and all(d.closed for d in drivers)  # reopened once, both closed
                assert not outcomes and next(answers, None) is None  # stopped at the 3rd search, then exited
                assert "lo riapro" in log_text()
    finally:
        time.sleep = real_sleep


def test_menu_survives_errors():
    with tempfile.TemporaryDirectory() as folder:
        use_temp_folder(folder)

        def excel_open():
            raise PermissionError("contatti.xlsx è aperto in Excel")

        m.export_excel = excel_open
        answers = iter(["5", "0"])
        m.input = lambda prompt="": next(answers)
        m.run_menu()
        assert "Errore: contatti.xlsx è aperto in Excel" in log_text()
        assert next(answers, None) is None  # back to the menu, then exited normally


if __name__ == "__main__":
    test_dead_browser_leaves_search_to_redo()  # first: the later tests replace scrape_google_maps_query
    test_routine_drafts_even_if_chrome_fails()
    test_manual_searches_survive_a_chrome_crash()
    test_menu_survives_errors()
    print("OK")
