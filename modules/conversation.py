"""What the agent loop remembers between requests at the prompt (design and reasons: docs/CONVERSATION.md).

Only a request and the model's own final answer are kept, as plain text. Tool calls and their results are not: they are
large against an 8192-token context, and a model that needs a file again can read it again.
"""

MAX_EXCHANGES = 6
MAX_CHARS = 6000          # all kept text together; about 1500 tokens by the 4 characters per token rule (an estimate)
MAX_ANSWER_CHARS = 1500   # one answer, so a long listing cannot push everything else out
CUT = " [cut]"


class Conversation:
    def __init__(self):
        self._exchanges = []          # (request, answer) pairs, oldest first

    def __len__(self):
        return len(self._exchanges)

    def clear(self):
        self._exchanges = []

    def remember(self, request, answer):
        """Keep one finished exchange. Call it only for an answer the model gave."""
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[:MAX_ANSWER_CHARS - len(CUT)] + CUT
        if len(request) > MAX_ANSWER_CHARS:
            request = request[:MAX_ANSWER_CHARS - len(CUT)] + CUT
        self._exchanges.append((request, answer))
        self._exchanges = self._exchanges[-MAX_EXCHANGES:]
        while len(self._exchanges) > 1 and sum(len(q) + len(a) for q, a in self._exchanges) > MAX_CHARS:
            self._exchanges.pop(0)

    def messages(self):
        """The earlier exchanges as chat messages, to go in front of the new request."""
        out = []
        for request, answer in self._exchanges:
            out.append({"role": "user", "content": request})
            out.append({"role": "assistant", "content": answer})
        return out
