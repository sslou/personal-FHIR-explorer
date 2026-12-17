"""Patient-facing synthetic profiles currently listed for Epic's FHIR sandbox.

Keep this roster limited to profiles with MyChart credentials on Epic's public
Sandbox Test Data page. Credentials are intentionally never stored here.
"""

EPIC_SANDBOX_TEST_PATIENTS_URL = "https://fhir.epic.com/Documentation?docId=testpatients"

SANDBOX_TEST_PATIENTS: dict[str, dict[str, str]] = {
    "erXuFYUfucBZaryVksYEcMg3": {
        "name": "Camila Lopez",
        "data": "Labs, diagnostic reports, goals, medications, and procedures",
    },
    "eq081-VQEgP8drUUqCWzHfw3": {
        "name": "Derrick Lin",
        "data": "Care plans, conditions, goals, medications, and smoking history",
    },
    "eAB3mDIBBcyUKviyzrxsnAw3": {
        "name": "Desiree Powell",
        "data": "Immunizations and vital signs",
    },
}

DEFAULT_SANDBOX_TEST_PATIENT_ID = "erXuFYUfucBZaryVksYEcMg3"
