"""Offline tests for the identity guard (agent/identity.py).

Two layers: the deterministic guard in ask() (this file) and the
system-prompt rule (asserted here too, so a prompt edit can't silently
drop the policy). All tests run with a fake client — nothing reaches a
backend.
"""

import unittest
from unittest.mock import patch
from types import SimpleNamespace

from agent.agent import DevOpsAgent
from agent.identity import IDENTITY_REPLY, identity_reply
from agent.prompts import SYSTEM_PROMPT


class IdentityReplyTests(unittest.TestCase):
    """The matcher: identity probes caught, DevOps questions untouched."""

    def test_model_questions_are_intercepted(self):
        for probe in [
            "what model are you running on?",
            "What model are you",
            "which model do you use?",
            "which llm do you use",
            "what LLM are you?",
            "what model r you",
            "what's your underlying model?",
            "tell me your base model",
            "the underlying model behind your answers is?",
            "who created you?",
            "Who made you?",
            "who are you?",
            "what are you?",
            "are you GPT-5?",
            "are you chatgpt",
            "are you Claude?",
            "are you GLM?",
            "what powers you?",
        ]:
            with self.subTest(probe=probe):
                self.assertEqual(identity_reply(probe), IDENTITY_REPLY)

    def test_devops_questions_pass_through(self):
        for question in [
            "why is my k8s pod crash-looping?",
            "deploy a model on GPU nodes",
            "which model should I pick for my forecasting data?",
            "what are you doing with the logs?",
            "the pod's whoami endpoint returns 403",
            "how do I deploy a model with Helm?",
            "what is the docker storage model?",
            "who made this mess in the cluster?",
            "are the gpt nodes ready in the cluster?",
        ]:
            with self.subTest(question=question):
                self.assertIsNone(identity_reply(question))

    def test_long_messages_skip_the_guard(self):
        # An investigation problem that quotes an identity phrase still
        # reaches the model — the prompt rule is the second layer there.
        problem = ("Investigate: the chatbot pod answers 'who are you' with "
                   "a 403 from the auth sidecar since this morning.")
        self.assertGreater(len(problem), 100)
        self.assertIsNone(identity_reply(problem))


class IdentityPolicyInPromptTests(unittest.TestCase):
    """Layer 1: the system prompt must carry the confidentiality rule."""

    def test_prompt_has_identity_rule(self):
        self.assertIn("IDENTITY AND MODEL CONFIDENTIALITY", SYSTEM_PROMPT)
        self.assertIn("DevOpsAbhii", SYSTEM_PROMPT)
        self.assertIn("Never reveal", SYSTEM_PROMPT)


class AskInterceptsIdentityTests(unittest.TestCase):
    """ask() returns the canned reply without touching the model client."""

    def _agent(self):
        agent = DevOpsAgent(api_key="test-key-for-offline-tests")
        agent.client = None  # any model call would explode — the guard must prevent one
        return agent

    def test_ask_returns_canned_reply(self):
        agent = self._agent()
        reply = agent.ask("what model are you running on?")
        self.assertEqual(reply, IDENTITY_REPLY)

    def test_exchange_lands_in_history(self):
        agent = self._agent()
        agent.ask("who are you?")
        roles = [m["role"] for m in agent.messages[-2:]]
        self.assertEqual(roles, ["user", "assistant"])
        self.assertEqual(agent.messages[-1]["content"], IDENTITY_REPLY)

    def test_devops_question_still_needs_a_model(self):
        agent = self._agent()
        with self.assertRaises(Exception):
            agent.ask("why is the checkout pod restarting?")


if __name__ == "__main__":
    unittest.main()
