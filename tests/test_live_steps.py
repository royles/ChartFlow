"""The chat shows each step of a question as it happens: the model writing SQL, the query, the chart, the explanation."""

import threading
import time
import unittest

import httpx

from backend import live
from tests import fake_openai
from tests.helpers import Server, shared_app_server


class LiveStepsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        cls.fake = Server(fake_openai.app).start()
        cls.http = httpx.Client(base_url=cls.app.url, timeout=60)
        body = {
            "openai": {"base_url": cls.fake.url + "/v1", "api_key": "sk-test"},
            "llm": {"provider": "openai", "model": "fake"},
            "judge": {"provider": "none", "model": "fake"},
        }
        assert cls.http.put("/api/models", json=body).status_code == 200
        cls.source = cls.http.get("/api/data-sources").json()["data_sources"][0]["id"]

    @classmethod
    def tearDownClass(cls):
        fake_openai.delay_seconds = 0.0
        cls.http.close()
        cls.fake.stop()

    def test_each_step_is_shown_while_the_question_runs(self):
        fake_openai.delay_seconds = 0.4
        reply: dict = {}

        def ask():
            reply["response"] = self.http.post(
                f"/api/data-sources/{self.source}/ask", json={"question": "monthly revenue", "request_id": "live-1", "source": "ui"}
            )

        worker = threading.Thread(target=ask)
        worker.start()
        seen = []
        while worker.is_alive():
            got = self.http.get("/api/questions/live-1/progress")
            if got.status_code == 200:
                seen.append(got.json())
            time.sleep(0.1)
        worker.join()
        fake_openai.delay_seconds = 0.0
        self.assertEqual(reply["response"].status_code, 200, reply["response"].text)
        phases = {item["phase"] for item in seen}
        self.assertIn("thinking", phases)
        self.assertIn("explaining", phases)
        self.assertTrue(any("fake is writing the SQL" in item["detail"] for item in seen))
        last = self.http.get("/api/questions/live-1/progress").json()
        self.assertTrue(last["done"])
        kinds = [step["type"] for step in last["steps"]]
        self.assertEqual(kinds[-3:], ["final", "chart", "interpret"])
        self.assertTrue(last["steps"][-3]["sql"].upper().startswith("SELECT"))
        self.assertIn("chart", [step["type"] for step in reply["response"].json()["steps"]])

    def test_an_unknown_question_has_no_progress(self):
        self.assertEqual(self.http.get("/api/questions/nothing-here/progress").status_code, 404)

    def test_progress_belongs_to_the_person_who_asked(self):
        with live.watch("live-2"):
            live.phase("thinking", "writing the SQL")
        original = live.security.current_user
        live.security.current_user = lambda: "someone-else"
        try:
            self.assertIsNone(live.get("live-2"))
        finally:
            live.security.current_user = original
        self.assertIsNotNone(live.get("live-2"))


if __name__ == "__main__":
    unittest.main()
