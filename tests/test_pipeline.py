import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from exhibition_intel.demo import DemoLLM, build_demo_tools
from exhibition_intel.models import ExhibitionInput
from exhibition_intel.pipeline import ResearchPipeline
from exhibition_intel.storage import ResearchStore


class PipelineIntegrationTest(unittest.TestCase):
    def test_complete_demo_persists_every_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "research.db")
            store = ResearchStore(database)
            pipeline = ResearchPipeline(store, build_demo_tools(), DemoLLM(), max_workers=4)
            job_id = asyncio.run(
                pipeline.run([ExhibitionInput("Future Industries Expo 2026", 2026, "Industrial Technology")])
            )

            job = store.get_job(job_id)
            self.assertEqual(job["status"], "completed")
            self.assertEqual(job["company_count"], 10)
            self.assertEqual(job["completed_company_count"], 10)
            self.assertEqual(job["failed_company_count"], 0)

            companies = store.list_companies(job_id)
            decisions = {company["confirmed_name"]: company["filter_json"]["decision"] for company in companies}
            self.assertEqual(decisions["Aster Robotics GmbH"], "Keep")
            self.assertEqual(decisions["MicroForge Labs Ltd"], "Remove")
            self.assertEqual(decisions["QuantaSight Analytics BV"], "Review")

            critics = {company["confirmed_name"]: company["critic_json"]["recommendation"] for company in companies}
            self.assertEqual(critics["MicroForge Labs Ltd"], "Reject")
            self.assertEqual(critics["QuantaSight Analytics BV"], "Review")

            detail = store.get_company_detail(companies[0]["id"])
            names = [run["agent_name"] for run in detail["agent_runs"]]
            self.assertEqual(
                names,
                [
                    "agent_2_company_identity",
                    "agent_3a_source_collection",
                    "agent_3b_research_reading",
                    "agent_3c_profile_structuring",
                    "agent_4_market_relevance",
                    "agent_5_outreach_filter",
                    "agent_6_outreach_strategy",
                    "agent_7_critic",
                ],
            )
            structuring_input = next(
                run["input_json"] for run in detail["agent_runs"] if run["agent_name"] == "agent_3c_profile_structuring"
            )
            self.assertNotIn("extracted_text", json.dumps(structuring_input))
            self.assertGreaterEqual(len(detail["source_documents"]), 2)

            with sqlite3.connect(database) as db:
                for table in (
                    "source_documents", "research_memos", "company_profiles", "market_analyses",
                    "filter_decisions", "outreach_strategies", "critic_reports", "agent_runs", "events",
                ):
                    count = db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                    self.assertGreater(count, 0, table)

    def test_manual_company_input_skips_discovery_and_runs_selected_companies(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "manual.db"))
            pipeline = ResearchPipeline(store, build_demo_tools(), DemoLLM(), max_workers=2)
            job_id = asyncio.run(
                pipeline.run(
                    [ExhibitionInput("Future Industries Expo 2026", 2026, "Industrial Technology")],
                    manual_company_names=["Aster Robotics GmbH", "QuantaSight Analytics BV"],
                )
            )

            job = store.get_job(job_id)
            self.assertEqual(job["company_count"], 2)
            self.assertEqual(job["completed_company_count"], 2)
            companies = store.list_companies(job_id)
            self.assertEqual(
                {company["raw_name"] for company in companies},
                {"Aster Robotics GmbH", "QuantaSight Analytics BV"},
            )
            with sqlite3.connect(store.path) as db:
                discovery_runs = db.execute(
                    "SELECT COUNT(*) FROM agent_runs WHERE agent_name='agent_1_exhibitor_discovery'"
                ).fetchone()[0]
                manual_artifacts = db.execute(
                    "SELECT COUNT(*) FROM artifacts WHERE stage='manual_company_input'"
                ).fetchone()[0]
            self.assertEqual(discovery_runs, 0)
            self.assertEqual(manual_artifacts, 1)


if __name__ == "__main__":
    unittest.main()
