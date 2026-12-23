"""P3 tests: 14-specialist AGENT.md rendering, least-privilege skills, and drift/loop guards."""

from __future__ import annotations

import unittest

from pilot.agents import (
    check_agent_guard,
    load_roster,
    render_agent_md,
    validate_skill_for_agent,
)

STUCK_OPTIONS = ["Try again", "Skip this", "Change the plan", "Explain"]


class TestP3Team(unittest.TestCase):
    def test_all_14_agents_have_agent_md_and_least_privilege(self) -> None:
        roster = load_roster()
        self.assertEqual(len(roster), 14)

        for name, spec in roster.items():
            md = render_agent_md(name)
            self.assertIn("# ", md)
            self.assertIn(name, md)
            self.assertIn(spec["role"], md)
            self.assertIn(spec["effort"], md)
            self.assertIn("20", md)
            self.assertIn("memory", md.lower())
            self.assertIn("write", md.lower())
            self.assertIn("skill", md.lower())

            for skill in spec["skills"]:
                self.assertIn(skill, md)
                self.assertTrue(validate_skill_for_agent(name, skill))

            for write_path in spec["write_paths"]:
                self.assertIn(write_path, md)

            self.assertFalse(validate_skill_for_agent(name, "nonexistent-skill"))

        self.assertFalse(validate_skill_for_agent("tester", "research"))

    def test_drift_and_loop_guards_return_stuck_card(self) -> None:
        step_limit_res = check_agent_guard(
            "backend",
            step_count=20,
            action="edit:pilot/cli.py",
            recent_actions=[],
        )
        self.assertTrue(step_limit_res["stuck"])
        self.assertEqual(step_limit_res["options"], STUCK_OPTIONS)

        loop_res = check_agent_guard(
            "backend",
            step_count=3,
            action="edit:pilot/cli.py",
            recent_actions=["edit:pilot/cli.py", "edit:pilot/cli.py"],
        )
        self.assertTrue(loop_res["stuck"])
        self.assertEqual(loop_res["options"], STUCK_OPTIONS)

        drift_res = check_agent_guard(
            "tester",
            step_count=1,
            action="write:pilot/cli.py",
            recent_actions=[],
        )
        self.assertTrue(drift_res["stuck"])
        self.assertEqual(drift_res["options"], STUCK_OPTIONS)

        normal_res = check_agent_guard(
            "tester",
            step_count=1,
            action="write:tests/test_x.py",
            recent_actions=[],
        )
        self.assertFalse(normal_res["stuck"])


if __name__ == "__main__":
    unittest.main()
