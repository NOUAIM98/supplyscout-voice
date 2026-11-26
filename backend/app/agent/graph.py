from langgraph.graph import END, START, StateGraph

from .nodes import AgentDependencies, LeadNodes
from .state import LeadAgentState


class LeadAgent:
    """Re-entered per HTTP call; state is rebuilt from the DB and routed from START."""

    def __init__(self, dependencies: AgentDependencies) -> None:
        nodes = LeadNodes(dependencies)
        builder = StateGraph(LeadAgentState)
        builder.add_node("check_call_allowed", nodes.check_call_allowed)
        builder.add_node("dispatch_qualification_call", nodes.dispatch_qualification_call)
        builder.add_node("store_qualification", nodes.store_qualification)
        builder.add_node("score_lead", nodes.score_lead)
        builder.add_node("request_viewing", nodes.request_viewing)
        builder.add_node("complete", nodes.complete)

        builder.add_conditional_edges(START, self._entry, {
            "check_call_allowed": "check_call_allowed",
            "dispatch_qualification_call": "dispatch_qualification_call",
            "stop": END,
        })
        builder.add_conditional_edges(
            "check_call_allowed",
            lambda s: "dispatch" if s["workflow_status"] == "call_queued" else "stop",
            {"dispatch": "dispatch_qualification_call", "stop": END},
        )
        builder.add_conditional_edges(
            "dispatch_qualification_call",
            lambda s: "store" if s["workflow_status"] == "call_in_progress" and s.get("outcome")
            else "stop",
            {"store": "store_qualification", "stop": END},
        )
        builder.add_edge("store_qualification", "score_lead")
        builder.add_conditional_edges("score_lead", self._after_score, {
            "request_viewing": "request_viewing", "complete": "complete", "stop": END,
        })
        builder.add_edge("request_viewing", "complete")
        builder.add_edge("complete", END)
        self.graph = builder.compile()

    @staticmethod
    def initial_state(lead_id: str) -> LeadAgentState:
        return {
            "lead_id": lead_id, "workflow_status": "lead_received", "outcome": None,
            "score": None, "score_band": None, "compliance_flags": [],
            "blocked_reason": None, "viewing_id": None, "errors": [],
            "knowledge_chunk_ids": [],
        }

    def run(self, state: LeadAgentState) -> LeadAgentState:
        return self.graph.invoke(state)

    def run_with_transitions(self, state: LeadAgentState) -> tuple[LeadAgentState, list[str]]:
        current = dict(state)
        transitions = []
        for event in self.graph.stream(state, stream_mode="updates"):
            for update in event.values():
                if update:
                    current.update(update)
                    transitions.append(update["workflow_status"])
        return current, transitions

    @staticmethod
    def _entry(state: LeadAgentState) -> str:
        status = state["workflow_status"]
        if status == "lead_received":
            return "check_call_allowed"
        if status == "call_queued":
            return "dispatch_qualification_call"
        return "stop"

    @staticmethod
    def _after_score(state: LeadAgentState) -> str:
        if state["workflow_status"] != "qualified" or state.get("compliance_flags"):
            return "stop"
        outcome = state.get("outcome") or {}
        if state.get("score_band") != "invalid" and outcome.get("viewing_requested") == "yes":
            return "request_viewing"
        return "complete"
