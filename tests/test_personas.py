from itops_agent.agents.personas import SUMMARY_AGENT, SUPPORT_AGENT
from itops_agent.agents.support_agent import HANDOFF_TOOL, tools_for
from itops_agent.tools.knowledge_tools import TOOL_DEFINITIONS


def test_support_agent_tools_come_from_its_skills():
    names = [t["name"] for t in tools_for(SUPPORT_AGENT)]
    assert set(names) == {t["name"] for t in TOOL_DEFINITIONS} | {HANDOFF_TOOL}
    assert SUPPORT_AGENT.skill_for_tool("search_change_requests") == "change-correlation"
    assert all(t["strict"] for t in tools_for(SUPPORT_AGENT))


def test_summary_agent_has_skills_but_no_tools():
    assert SUMMARY_AGENT.tool_names == ()
    assert {s.name for s in SUMMARY_AGENT.skills} == {"grounded-summary", "step-extraction", "record-linking",
                                                      "gap-reporting"}


def test_system_prompts_render_persona_and_skills_and_are_stable():
    prompt = SUPPORT_AGENT.system_prompt()
    assert prompt.startswith("You are the Support Agent")
    assert "<skills>" in prompt and "incident-triage" in prompt and HANDOFF_TOOL in prompt
    assert prompt == SUPPORT_AGENT.system_prompt()  # frozen -> cacheable
    assert "## Summary" in SUMMARY_AGENT.system_prompt()


def test_handoff_schema_requires_clarification_fields():
    from itops_agent.agents.support_agent import HANDOFF_DEFINITION
    schema = HANDOFF_DEFINITION["input_schema"]
    assert set(schema["required"]) == set(schema["properties"])  # strict: every property is required
    assert schema["properties"]["clarification_question"]["type"] == "string"
    options = schema["properties"]["clarification_options"]
    assert options["type"] == "array"
    assert options["items"] == {"type": "string"}
    prompt = SUPPORT_AGENT.system_prompt()
    assert "clarification_question" in prompt
    assert "at most 80 characters" in prompt and "at most 400 characters" in prompt
    assert "Never placeholders" in prompt and "do not ask again" in prompt
