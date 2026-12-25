"""A stand-in for the Anthropic client, so agent tests run offline and free.

It plays back scripted responses in order and records every request, so a test
can check what the agent sent back (for example, that each tool_use got its
tool_result).
"""

from types import SimpleNamespace


def text(value):
    return SimpleNamespace(type="text", text=value)


def tool_use(id_, name, input_):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)


def response(*content, stop_reason="tool_use"):
    return SimpleNamespace(content=list(content), stop_reason=stop_reason)


class FakeClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # Copy the message list: the agent keeps appending to the same list.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("The agent made more model calls than the test scripted.")
        return self._responses.pop(0)
