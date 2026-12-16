"""Example external agent used by the self-test; it never edits the engine."""
from content_platform.models import Agent, Context, Item, StageFailure


class ProbeAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        item.data["probe"] = "processed"
        return "success"


class FailingAgent(Agent):
    def process(self, item: Item, context: Context) -> str:
        raise RuntimeError("intentional probe failure")


class GlobalFailAgent(Agent):
    def discover(self, context: Context):
        raise StageFailure("PROBE_GLOBAL", "intentional global probe failure")
