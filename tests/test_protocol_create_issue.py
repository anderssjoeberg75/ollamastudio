"""Regression tests for the agent's create_issue tool."""

import unittest
from unittest.mock import patch

from studio.codex import protocol
from studio.codex.permissions import AgentRun


class CreateIssueTests(unittest.TestCase):
    def test_github_issue(self):
        ctx = AgentRun(lambda event: None, mode="full")
        args = {"title": "test", "description": "details", "labels": "bug"}
        with patch.object(protocol, "git_remote_info", return_value={"provider": "github"}), patch.object(
            protocol, "github_create_issue", return_value=(True, "https://example.invalid/1")
        ) as create:
            result, event = protocol.agent_tool_exec("create_issue", args, ctx)
        self.assertTrue(result.startswith("OK:"), result)
        self.assertTrue(event["ok"])
        self.assertEqual(ctx.issues_created, 1)
        create.assert_called_once_with("test", "details", labels="bug")

    def test_no_remote(self):
        ctx = AgentRun(lambda event: None, mode="full")
        with patch.object(protocol, "git_remote_info", return_value=None), patch.object(
            protocol, "github_create_issue"
        ) as create, patch.object(protocol, "gitlab_create_issue") as gitlab:
            result, _ = protocol.agent_tool_exec("create_issue", {"title": "test"}, ctx)
        self.assertIn("could not determine git provider", result)
        create.assert_not_called()
        gitlab.assert_not_called()

    def test_gitlab_issue(self):
        ctx = AgentRun(lambda event: None, mode="full")
        with patch.object(protocol, "git_remote_info", return_value={"provider": "gitlab"}), patch.object(
            protocol, "gitlab_create_issue", return_value=(True, "https://example.invalid/2")
        ) as create, patch.object(protocol, "github_create_issue") as github:
            result, event = protocol.agent_tool_exec("create_issue", {"title": "test"}, ctx)
        self.assertTrue(result.startswith("OK:"), result)
        self.assertTrue(event["ok"])
        self.assertEqual(ctx.issues_created, 1)
        create.assert_called_once_with("test", "", labels="security")
        github.assert_not_called()

    def test_denied_issue_does_not_call_provider(self):
        ctx = AgentRun(lambda event: None, mode="ask", headless=True)
        with patch.object(protocol, "git_remote_info", return_value={"provider": "github"}), patch.object(
            protocol, "github_create_issue"
        ) as create:
            _, event = protocol.agent_tool_exec("create_issue", {"title": "test"}, ctx)
        self.assertTrue(event["denied"])
        create.assert_not_called()
