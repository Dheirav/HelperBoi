"""The router: pick the skills a request needs by embedding similarity, with no chat-model call (docs/M3.md).

Why the router decides and not the model: a 7B model asked to choose a skill adds a turn and a failure point,
while matching the request to each skill's text costs about 15 ms once the embedding model is loaded
(docs/M3.md section 8). This is condition C of the evaluation, and later the CLI.

What it does and does not do. It ranks the skills by cosine similarity between the request and each skill's
text (`skillindex.router_text`) and keeps the top `top_k`. It knows nothing about which skills a task needs, so
the evaluation can count a miss. It matches on topic words and not on the verb, which the probe showed
(a request naming `notes/budget.md` went to the notes and quiz skills). That is a property to measure, and not
something to patch here with rules written against the evaluation's own tasks.

Embeddings go through Ollama's `/api/embed`. No query or document prefix is added, because the probe found the
`search_query:` and `search_document:` prefixes made routing worse on 24 prompts of my own.
"""
import math
import time
from dataclasses import dataclass

from modules.llm_client import LLMAPIError, LLMError
from modules.ollama_chat import ollama_request
from modules.platform_compat import ollama_endpoint
from modules.skillindex import router_text

EMBED_MODEL = "nomic-embed-text"
TOP_K = 2
# The server cuts an input silently at 2048 tokens (seen on 2026-12-10), so a long request is cut here, in the
# open, well under that. Routing needs the start of a request, not its whole text.
QUERY_LIMIT = 1500


@dataclass(frozen=True)
class Routing:
    skills: tuple          # the chosen skill names, best first
    scores: dict           # every skill's cosine similarity, so a close call can be seen in the record
    seconds: float         # the embedding call for the request, kept out of the model's own timings


class Embedder:
    """`/api/embed` on one Ollama server, failing the same ways as the chat client."""

    def __init__(self, model=EMBED_MODEL, endpoint=None, request_timeout=60.0, keep_alive="30m"):
        self.model = model
        self.endpoint = (endpoint or ollama_endpoint()).rstrip("/")
        self.request_timeout = request_timeout
        self.keep_alive = keep_alive

    def embed(self, texts):
        if not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
            # An empty input comes back as zero vectors with no error (seen on 2026-12-10), which would shift
            # every later vector one place, so it is refused before it is sent.
            raise ValueError("embed needs at least one text, and no text may be empty")
        data = ollama_request(self.endpoint, "POST", "/api/embed",
                              {"model": self.model, "input": list(texts), "keep_alive": self.keep_alive},
                              self.request_timeout)
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise LLMError(f"asked for {len(texts)} embeddings and got "
                           f"{len(vectors) if isinstance(vectors, list) else 'none'}")
        width = len(vectors[0]) if isinstance(vectors[0], list) else 0
        for v in vectors:
            if (not isinstance(v, list) or len(v) != width or width == 0
                    or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in v)):
                raise LLMError("the embedding vectors were not lists of numbers of one length")
        return vectors

    def ensure_ready(self):
        """Refuse early if the model is not pulled or is not an embedding model. Returns what a record carries."""
        tags = ollama_request(self.endpoint, "GET", "/api/tags", None, 30).get("models") or []
        wanted = self.model if ":" in self.model else self.model + ":latest"
        entry = next((m for m in tags if wanted in (m.get("name"), m.get("model"))), None)
        if entry is None:
            raise LLMAPIError(404, f"embedding model '{self.model}' is not pulled on this server")
        show = ollama_request(self.endpoint, "POST", "/api/show", {"model": self.model}, 30)
        caps = show.get("capabilities") or []
        if "embedding" not in caps:
            raise LLMError(f"{self.model} does not list embedding support (capabilities: {caps})")
        return {"embed_model": self.model, "embed_model_digest": entry.get("digest")}


def cosine(a, b):
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        raise LLMError("an embedding vector had no length, so similarity is undefined")
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


class Router:
    def __init__(self, index, embedder, top_k=TOP_K):
        if top_k < 1:
            raise ValueError("top_k must be at least 1")
        self.index, self.embedder, self.top_k = index, embedder, top_k
        self._names = list(index)
        self._vectors = None

    def prepare(self):
        """Embed every skill's text once. The skills do not change during a run, so this is not repeated per
        request. The first call also loads the embedding model (about 22 s on 2026-12-10), so it is timed apart
        from the requests, like the chat model's warm-up."""
        started = time.monotonic()
        self._vectors = self.embedder.embed([router_text(self.index[n]) for n in self._names])
        return time.monotonic() - started

    def route(self, request):
        if self._vectors is None:
            raise RuntimeError("prepare() has not been called, so the skills have no vectors yet")
        if not isinstance(request, str) or not request.strip():
            raise ValueError("an empty request cannot be routed")
        started = time.monotonic()
        query = self.embedder.embed([request.strip()[:QUERY_LIMIT]])[0]
        if len(query) != len(self._vectors[0]):
            raise LLMError("the request vector and the skill vectors have different lengths")
        scores = {n: cosine(query, v) for n, v in zip(self._names, self._vectors)}
        ranked = sorted(self._names, key=lambda n: (-scores[n], n))     # ties go to the earlier name, so it is stable
        return Routing(skills=tuple(ranked[:self.top_k]), scores=scores, seconds=time.monotonic() - started)
