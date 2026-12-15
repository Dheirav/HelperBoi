"""The router (modules/router.py) against a fake /api/embed server whose vectors are keyword counts, so what the
router picks can be worked out by hand."""
import unittest

from modules.llm_client import LLMAPIError, LLMConnectionError, LLMError
from modules.router import QUERY_LIMIT, TOP_K, Embedder, Router, cosine
from modules.skillindex import SkillInfo, load_index, router_text
from test_ollama_chat import Fake

WORDS = ("file", "app", "note", "quiz", "web")


def vector(text):
    t = text.lower()
    return [float(t.count(w)) for w in WORDS] + [0.01]         # the last number keeps a vector from being all zero


INDEX = {
    "apps": SkillInfo("apps", "Open an app or a web address.", ("open_app", "open_url")),
    "files": SkillInfo("files", "Read and write a file.", ("read_file", "write_file")),
    "notes": SkillInfo("notes", "Create a note.", ("create_note",)),
    "quiz": SkillInfo("quiz", "Run a quiz.", ("create_question",)),
}


class Served(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.fake.routes[("POST", "/api/embed")] = lambda b: (200, {"embeddings": [vector(t) for t in b["input"]]})
        self.embedder = Embedder(endpoint=self.fake.url)

    def embeds(self):
        return [b for m, p, b in self.fake.seen if p == "/api/embed"]


class EmbedderCalls(Served):
    def test_one_request_carries_the_model_every_text_and_the_keep_alive(self):
        out = self.embedder.embed(["a file", "a note"])
        self.assertEqual(out, [vector("a file"), vector("a note")])
        self.assertEqual(self.embeds(), [{"model": "nomic-embed-text", "input": ["a file", "a note"], "keep_alive": "30m"}])

    def test_no_text_or_a_blank_text_is_refused_before_anything_is_sent(self):
        for bad in ([], [""], ["ok", "   "], [None]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.embedder.embed(bad)
        self.assertEqual(self.embeds(), [])

    def test_a_wrong_number_of_vectors_is_an_error_and_not_a_shifted_answer(self):
        self.fake.routes[("POST", "/api/embed")] = lambda b: (200, {"embeddings": [[1.0, 2.0]]})
        with self.assertRaisesRegex(LLMError, "asked for 2 embeddings and got 1"):
            self.embedder.embed(["a", "b"])

    def test_more_vectors_than_texts_is_also_an_error(self):
        self.fake.routes[("POST", "/api/embed")] = lambda b: (200, {"embeddings": [[1.0], [2.0], [3.0]]})
        with self.assertRaisesRegex(LLMError, "asked for 2 embeddings and got 3"):
            self.embedder.embed(["a", "b"])

    def test_a_reply_without_embeddings_is_an_error(self):
        self.fake.routes[("POST", "/api/embed")] = lambda b: (200, {"embeddings": None})
        with self.assertRaisesRegex(LLMError, "got none"):
            self.embedder.embed(["a"])

    def test_vectors_that_are_ragged_empty_or_not_numbers_are_an_error(self):
        for bad in ([[1.0, 2.0], [1.0]], [[]], [["x", "y"]], [[True, False]], ["ab"]):
            with self.subTest(bad=bad):
                self.fake.routes[("POST", "/api/embed")] = lambda b, bad=bad: (200, {"embeddings": bad})
                with self.assertRaisesRegex(LLMError, "not lists of numbers"):
                    self.embedder.embed(["a"] * len(bad))

    def test_a_server_error_keeps_its_status_and_message(self):
        self.fake.routes[("POST", "/api/embed")] = lambda b: (500, {"error": "model failed to load"})
        with self.assertRaises(LLMAPIError) as caught:
            self.embedder.embed(["a"])
        self.assertIn("model failed to load", str(caught.exception))

    def test_a_server_that_is_not_there_is_a_connection_error(self):
        self.fake.close()
        with self.assertRaises(LLMConnectionError):
            Embedder(endpoint=self.fake.url, request_timeout=2).embed(["a"])


class EmbedderReadiness(Served):
    def tags(self, names):
        self.fake.routes[("GET", "/api/tags")] = lambda b: (200, {"models": [
            {"name": n, "model": n, "digest": "abc123", "details": {}} for n in names]})

    def test_a_ready_model_returns_its_name_and_digest(self):
        self.tags(["nomic-embed-text:latest"])
        self.fake.routes[("POST", "/api/show")] = lambda b: (200, {"capabilities": ["embedding"]})
        self.assertEqual(self.embedder.ensure_ready(), {"embed_model": "nomic-embed-text", "embed_model_digest": "abc123"})
        self.assertEqual([b for m, p, b in self.fake.seen if p == "/api/show"], [{"model": "nomic-embed-text"}])

    def test_a_model_that_is_not_pulled_is_a_404(self):
        self.tags(["qwen2.5:7b"])
        with self.assertRaises(LLMAPIError) as caught:
            self.embedder.ensure_ready()
        self.assertEqual(caught.exception.status_code, 404)
        self.assertIn("not pulled", str(caught.exception))

    def test_a_model_without_embedding_support_is_refused(self):
        self.tags(["nomic-embed-text:latest"])
        self.fake.routes[("POST", "/api/show")] = lambda b: (200, {"capabilities": ["completion"]})
        with self.assertRaisesRegex(LLMError, "does not list embedding support"):
            self.embedder.ensure_ready()


class Similarity(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(cosine([1, 0], [1, 0]), 1.0)
        self.assertAlmostEqual(cosine([1, 0], [0, 1]), 0.0)
        self.assertAlmostEqual(cosine([1, 1], [2, 2]), 1.0)             # length does not matter
        self.assertAlmostEqual(cosine([1, 0], [-1, 0]), -1.0)
        self.assertAlmostEqual(cosine([1, 2, 3], [3, 2, 1]), 10 / 14)

    def test_a_vector_with_no_length_is_an_error_on_either_side(self):
        for a, b in (([0, 0], [1, 0]), ([1, 0], [0, 0])):
            with self.assertRaisesRegex(LLMError, "no length"):
                cosine(a, b)


class Routing(Served):
    def router(self, **kw):
        r = Router(INDEX, self.embedder, **kw)
        r.prepare()
        return r

    def test_prepare_embeds_every_skill_text_once_in_index_order(self):
        r = Router(INDEX, self.embedder)
        seconds = r.prepare()
        self.assertGreaterEqual(seconds, 0.0)
        self.assertEqual(self.embeds()[0]["input"], [router_text(INDEX[n]) for n in INDEX])
        self.assertEqual(len(self.embeds()), 1)

    def test_routing_before_prepare_is_a_programming_error(self):
        with self.assertRaisesRegex(RuntimeError, "prepare"):
            Router(INDEX, self.embedder).route("open the app")

    def test_the_top_two_are_the_closest_two_best_first(self):
        # "file" appears in the files text, "app" and "web" in the apps text: the request is about both.
        out = self.router().route("open the web app, then read the file file")
        self.assertEqual(out.skills, ("files", "apps"))
        self.assertEqual(set(out.scores), set(INDEX))
        self.assertGreater(out.scores["files"], out.scores["apps"])
        self.assertGreater(out.scores["apps"], out.scores["notes"])

    def test_the_skill_vectors_are_not_recomputed_for_each_request(self):
        r = self.router()
        for text in ("a file", "a note", "a quiz"):
            r.route(text)
        self.assertEqual(len(self.embeds()), 1 + 3)         # one for the skills, one per request

    def test_each_request_is_embedded_as_itself(self):
        r = self.router()
        r.route("  read the file  ")
        self.assertEqual(self.embeds()[-1]["input"], ["read the file"])

    def test_a_tie_goes_to_the_earlier_name(self):
        same = {n: SkillInfo(n, "Same words.", ("t",)) for n in ("zeta", "alpha", "mid")}
        r = Router(same, self.embedder, top_k=2)
        r.prepare()
        self.assertEqual(r.route("anything").skills, ("alpha", "mid"))

    def test_top_k_is_respected_and_cannot_exceed_the_skills(self):
        self.assertEqual(len(self.router(top_k=1).route("a file").skills), 1)
        self.assertEqual(len(self.router(top_k=3).route("a file").skills), 3)
        self.assertEqual(len(self.router(top_k=9).route("a file").skills), 4)
        self.assertEqual(TOP_K, 2)
        self.assertEqual(len(self.router().route("a file").skills), 2)

    def test_top_k_below_one_is_refused(self):
        with self.assertRaises(ValueError):
            Router(INDEX, self.embedder, top_k=0)

    def test_an_empty_request_is_refused_and_nothing_is_sent_for_it(self):
        r = self.router()
        before = len(self.embeds())
        for bad in ("", "   \n", None):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "empty request"):
                    r.route(bad)
        self.assertEqual(len(self.embeds()), before)

    def test_a_long_request_is_cut_in_the_open_at_the_limit(self):
        r = self.router()
        r.route("file " * 1000)
        sent = self.embeds()[-1]["input"][0]
        self.assertEqual(len(sent), QUERY_LIMIT)
        r.route("f" * QUERY_LIMIT)
        self.assertEqual(len(self.embeds()[-1]["input"][0]), QUERY_LIMIT)

    def test_a_request_vector_of_another_length_is_an_error(self):
        r = self.router()
        self.fake.routes[("POST", "/api/embed")] = lambda b: (200, {"embeddings": [[1.0, 2.0]]})
        with self.assertRaisesRegex(LLMError, "different lengths"):
            r.route("a file")

    def test_the_time_for_the_embedding_call_is_in_the_result(self):
        r = self.router()
        self.fake.delay = 0.2
        # Some slack, because the Windows clock can move in steps of about 16 ms: CI measured 0.046 s for a
        # 0.05 s wait. The delay is long enough that a time which left the call out would still be far below.
        self.assertGreaterEqual(r.route("a file").seconds, 0.15)


class WithTheRealSkills(Served):
    def test_four_real_skills_are_embedded_with_their_router_text_and_ranked(self):
        index = load_index()
        r = Router(index, self.embedder)
        r.prepare()
        self.assertEqual(self.embeds()[0]["input"], [router_text(i) for i in index.values()])
        self.assertEqual(len(r.route("quiz me").skills), 2)


if __name__ == "__main__":
    unittest.main()
