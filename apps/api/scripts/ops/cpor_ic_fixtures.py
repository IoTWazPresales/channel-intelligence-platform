"""Build the CPOR Import Centre proof workbooks (cip_test browser proof, 11 Dec 2026).

The case-ID column is named "Case Number", which neither stored layout knows, so the mapping step
is needed. Both files carry the planner case C26C00003 (latest-report safety) and a case ID CIP
does not have, plus a customer name that matches nothing (steward work).
Writes to storage/cip_test_cpor_ic/fixtures (git-ignored) and prints base64 for the browser.
"""
import base64
import io
import sys
from pathlib import Path

from openpyxl import Workbook

OUT = Path(__file__).resolve().parents[2] / "storage" / "cip_test_cpor_ic" / "fixtures"
OUT.mkdir(parents=True, exist_ok=True)


def historical() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Disti Sell out"
    ws.append(["Latest report (cip_test proof)"])
    ws.append(["Case Number", "Case Name", "Status", "Start From", "End on", "Distributor", "Dealer/Retailer",
               "Sales Model Name", "Estimate Qty", "Result"])
    ws.append(["C26C00003", "Planner case in the latest report", "Approved", 46113, 46203,
               "Unassigned Distributor", "Open Channel", "SKU-ALPHA-01", 10, 4])
    ws.append(["C24HIST01", "Past case not in CIP", "Approved", 45383, 45473,
               "Unassigned Distributor", "Acme Retail 2024", "SKU-ALPHA-01", 30, 12])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def payment() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Detail"
    ws.append(["Case Number", "Amount", "Payment Status", "Currency", "Customer", "Distributor", "Case Status",
               "Start From", "End on"])
    ws.append(["C26C00003", 250, "Paid", "USD", "Open Channel", "Unassigned Distributor", "Closed", 46113, 46203])
    ws.append(["C24NOCASE1", 400, "Pending", "USD", "Acme Retail 2024", "Unassigned Distributor", "Approved",
               45383, 45473])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    for name, fn in (("cpor_historical_latest_report.xlsx", historical), ("cpor_payment_report.xlsx", payment)):
        data = fn()
        (OUT / name).write_bytes(data)
        if which in ("both", name.split("_")[1]):
            print(name, len(data))
            print(base64.b64encode(data).decode())
