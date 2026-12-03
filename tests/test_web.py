import tempfile
import unittest
import zipfile
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from exhibition_intel.export import (
    BUNDLED_ARTIFACT_TOOL, BUNDLED_NODE, build_export_payload, build_job_workbook,
)
from exhibition_intel.models import AgentContext, ExhibitionInput, RawExhibitor
from exhibition_intel.storage import ResearchStore
from exhibition_intel.web import (
    parse_company_names, parse_exhibition_csv, parse_exhibition_form,
    parse_incremental_research,
)


_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _xlsx_sheet_names(workbook):
    root = ET.fromstring(workbook.read("xl/workbook.xml"))
    return [
        sheet.attrib["name"]
        for sheet in root.findall(".//{%s}sheet" % _SHEET_NS)
    ]


def _xlsx_sheet_cells(workbook, sheet_name):
    shared_strings = []
    if "xl/sharedStrings.xml" in workbook.namelist():
        shared_root = ET.fromstring(workbook.read("xl/sharedStrings.xml"))
        for item in shared_root.findall("{%s}si" % _SHEET_NS):
            shared_strings.append("".join(
                node.text or "" for node in item.iter("{%s}t" % _SHEET_NS)
            ))

    workbook_root = ET.fromstring(workbook.read("xl/workbook.xml"))
    sheet = next(
        item for item in workbook_root.findall(".//{%s}sheet" % _SHEET_NS)
        if item.attrib["name"] == sheet_name
    )
    relationship_id = sheet.attrib["{%s}id" % _OFFICE_REL_NS]
    relationships = ET.fromstring(workbook.read("xl/_rels/workbook.xml.rels"))
    relationship = next(
        item for item in relationships.findall("{%s}Relationship" % _PACKAGE_REL_NS)
        if item.attrib["Id"] == relationship_id
    )
    target = relationship.attrib["Target"].lstrip("/")
    if not target.startswith("xl/"):
        target = "xl/" + target

    sheet_root = ET.fromstring(workbook.read(target))
    cells = {}
    for cell in sheet_root.findall(".//{%s}c" % _SHEET_NS):
        cell_type = cell.attrib.get("t")
        if cell_type == "inlineStr":
            value = "".join(
                node.text or "" for node in cell.iter("{%s}t" % _SHEET_NS)
            )
        else:
            value_node = cell.find("{%s}v" % _SHEET_NS)
            value = value_node.text if value_node is not None and value_node.text else ""
            if cell_type == "s" and value:
                value = shared_strings[int(value)]
        cells[cell.attrib["r"]] = value
    return cells


def _xlsx_header_values(cells, row=4):
    return [
        value for reference, value in cells.items()
        if re.fullmatch(r"[A-Z]+%s" % row, reference)
    ]


class CsvParsingTest(unittest.TestCase):
    def test_dashboard_is_company_list_only_and_shows_supervisor_activity(self):
        project_root = Path(__file__).resolve().parents[1]
        index = (project_root / "exhibition_intel/static/index.html").read_text()
        script = (project_root / "exhibition_intel/static/app.js").read_text()

        self.assertIn('id="companyNames"', index)
        self.assertNotIn('id="csvFile"', index)
        self.assertNotIn("Discover from CSV", index)
        self.assertIn('id="supervisorActivity"', index)
        self.assertIn("renderSupervisorActivity", script)
        self.assertIn('event.event_type === "workflow_handoff"', script)
        self.assertIn('item.stage === "supervisor_focused_research"', script)

    def test_valid_csv(self):
        rows = parse_exhibition_csv("name,year,industry\nTest Expo,2027,Automation\n")
        self.assertEqual(rows[0].name, "Test Expo")
        self.assertEqual(rows[0].year, 2027)

    def test_missing_required_value(self):
        with self.assertRaisesRegex(ValueError, "requires name and year"):
            parse_exhibition_csv("name,year,industry\nTest Expo,,Automation\n")

    def test_manual_exhibition_form(self):
        item = parse_exhibition_form({"name": "Test Expo", "year": 2028, "industry": "Energy"})
        self.assertEqual(item.name, "Test Expo")
        self.assertEqual(item.year, 2028)
        self.assertEqual(item.industry, "Energy")

    def test_manual_company_names_are_trimmed_and_deduplicated(self):
        names = parse_company_names([" ACME ", "Beta Co., Ltd.", "acme", ""])
        self.assertEqual(names, ["ACME", "Beta Co., Ltd."])

    def test_manual_company_limit_supports_500_and_rejects_over_1000(self):
        names = parse_company_names(["Company %s" % number for number in range(500)])
        self.assertEqual(len(names), 500)
        with self.assertRaisesRegex(ValueError, "1,000"):
            parse_company_names(["Company %s" % number for number in range(1001)])

    def test_incremental_research_budget_is_bounded(self):
        parsed = parse_incremental_research(
            {"product_id": "p1", "question": "Find distributor evidence", "search_budget": 3}
        )
        self.assertEqual(parsed["search_budget"], 3)
        for budget in (0, 4, "many"):
            with self.assertRaisesRegex(ValueError, "1, 2, or 3"):
                parse_incremental_research(
                    {"product_id": "p1", "question": "Question", "search_budget": budget}
                )

    def test_incremental_research_exposes_live_search_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "progress.db"))
            job_id = store.create_job(1, "live")
            exhibition_id = store.create_exhibition(
                job_id, ExhibitionInput(name="Test Expo", year=2028, industry="Energy")
            )
            company_id = store.create_company(
                exhibition_id, RawExhibitor(company_name="Test Company")
            )
            request = store.create_incremental_research(
                company_id, "p1", "Find distributor evidence", 3
            )
            store.mark_incremental_progress(request["request_id"], 2)

            detail = store.get_company_detail(company_id)
            progress = detail["incremental_research"][0]
            self.assertEqual(progress["status"], "running")
            self.assertEqual(progress["completed_search_count"], 2)
            self.assertEqual(progress["search_budget"], 3)

            store.fail_interrupted_incremental_research()
            interrupted = store.get_company_detail(company_id)["incremental_research"][0]
            self.assertEqual(interrupted["status"], "failed")
            self.assertIn("restarted", interrupted["error"])

    @unittest.skipUnless(
        BUNDLED_NODE.is_file() and BUNDLED_ARTIFACT_TOOL.is_dir(),
        "bundled workbook runtime is unavailable",
    )
    def test_completed_job_exports_an_editable_xlsx(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(str(Path(directory) / "export.db"))
            job_id = store.create_job(1, "live")
            exhibition_id = store.create_exhibition(
                job_id, ExhibitionInput(name="Test Expo", year=2028, industry="Energy")
            )
            company_id = store.create_company(
                exhibition_id, RawExhibitor(company_name="Evidence Company")
            )
            store.save_company_triage(
                AgentContext(job_id, exhibition_id, company_id),
                {
                    "company_name": "Evidence Company",
                    "confirmed_name": "Evidence Company Ltd.",
                    "country": "Germany",
                    "website": "https://evidence.example",
                    "track": "foreign_to_china",
                    "tier": "B",
                    "score": 55,
                    "score_components": {"market_fit": 10},
                    "products": [{
                        "product_id": "p1", "name": "Energy module",
                        "evidence_urls": ["https://evidence.example/product"],
                    }],
                    "opportunities": [{
                        "product_id": "p1", "product_name": "Energy module",
                        "market_gap": "Localized distribution gap",
                        "differentiators": ["Compact design"],
                        "value_chain_fit": ["Distributor search"],
                        "confidence": "high",
                        "evidence_urls": ["https://evidence.example/product"],
                        "evidence_gaps": [],
                    }],
                    "revenue": {
                        "reported_value": 12000000, "reported_currency": "EUR",
                        "reported_year": 2027, "confidence": "medium",
                        "no_public_revenue": False,
                        "evidence_urls": ["https://evidence.example/annual-report"],
                    },
                    "china_presence": "absent",
                    "china_expansion_signal": "medium",
                    "overseas_expansion_signals": [],
                    "key_contacts": [{
                        "name": "Anna Schmidt",
                        "title": "VP International Expansion",
                        "department": "International Business",
                        "decision_area": "China market entry",
                        "priority": "primary",
                        "why_relevant": "Owns international expansion and partner-selection decisions.",
                        "public_email": "anna.schmidt@evidence.example",
                        "public_phone": "+49 30 555 0100",
                        "contact_page": "https://evidence.example/contact",
                        "linkedin_url": "https://www.linkedin.com/in/anna-schmidt-evidence",
                        "evidence_url": "https://evidence.example/leadership",
                        "verification_status": "verified",
                        "confidence": "high",
                        "verification_note": "Role confirmed on the official leadership page.",
                    }],
                    "overseas_demand_analysis": [{
                        "need": "China distributor and regulatory-entry support",
                        "why_now": "The company publicly identified China as an expansion market.",
                        "industry_trigger": "Grid modernization is increasing demand for compact energy modules.",
                        "target_countries": ["China"],
                        "altios_service": "Distributor search and market-entry setup",
                        "recommended_next_step": "Validate two distributor profiles",
                        "basis": "company_evidence",
                        "confidence": "high",
                        "evidence_urls": ["https://evidence.example/china-expansion"],
                        "assumptions": [],
                    }],
                    "recommended_next_steps": [{
                        "action": "Meet the VP International Expansion about China partner selection",
                        "owner_role": "VP International Expansion",
                        "country": "China",
                        "timeframe": "Next 6 months",
                        "altios_role": "Partner search and local entity advisory",
                        "basis": "company_evidence",
                        "evidence_urls": ["https://evidence.example/china-expansion"],
                    }],
                    "altios_covered": True,
                    "evidence_confidence": "medium",
                    "evidence_urls": ["https://evidence.example/about"],
                    "evidence_gaps": ["China distributor not yet verified"],
                },
            )
            store.set_company_status(company_id, "completed")
            store.update_job(job_id, "completed")

            payload = build_export_payload(store, job_id)
            self.assertEqual(payload["companies"][0]["triage_json"]["tier"], "B")
            output = Path(directory) / "research.xlsx"
            build_job_workbook(store, job_id, output)
            self.assertGreater(output.stat().st_size, 1000)
            with zipfile.ZipFile(output) as workbook:
                self.assertIn("xl/workbook.xml", workbook.namelist())
                self.assertIn("xl/worksheets/sheet1.xml", workbook.namelist())
                sheet_names = _xlsx_sheet_names(workbook)
                for expected_sheet in ("Contacts", "Next Steps", "Market Demands"):
                    self.assertIn(expected_sheet, sheet_names)

                visible_sheets = (
                    "Companies", "Opportunities", "Contacts", "Next Steps", "Market Demands",
                )
                sheet_cells = {
                    sheet_name: _xlsx_sheet_cells(workbook, sheet_name)
                    for sheet_name in visible_sheets
                }
                for sheet_name in visible_sheets:
                    headers = _xlsx_header_values(sheet_cells[sheet_name])
                    self.assertNotIn("Priority", headers, sheet_name)
                    self.assertFalse(
                        any("Tier" in header for header in headers),
                        "%s exposes a tier header" % sheet_name,
                    )

                company_headers = _xlsx_header_values(sheet_cells["Companies"])
                for expected_header in (
                    "Cited expansion signs", "Primary contact", "Next move / hypothesis",
                    "Altios opening / hypothesis", "Evidence quality",
                ):
                    self.assertIn(expected_header, company_headers)

                contacts_text = "\n".join(sheet_cells["Contacts"].values())
                self.assertIn("Anna Schmidt", contacts_text)
                self.assertIn("VP International Expansion", contacts_text)
                self.assertIn("https://evidence.example/contact", contacts_text)
                self.assertIn("https://evidence.example/leadership", contacts_text)

                next_steps_text = "\n".join(sheet_cells["Next Steps"].values())
                self.assertIn(
                    "Meet the VP International Expansion about China partner selection",
                    next_steps_text,
                )
                self.assertIn("Partner search and local entity advisory", next_steps_text)
                self.assertIn("https://evidence.example/china-expansion", next_steps_text)

                demands_text = "\n".join(sheet_cells["Market Demands"].values())
                self.assertIn("China distributor and regulatory-entry support", demands_text)
                self.assertIn("Observed company evidence", demands_text)
                self.assertIn("Distributor search and market-entry setup", demands_text)
                self.assertIn("https://evidence.example/china-expansion", demands_text)


if __name__ == "__main__":
    unittest.main()
