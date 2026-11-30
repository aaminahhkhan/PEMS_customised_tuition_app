import os
import requests
import json

# Load .env file manually
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
if os.path.exists(_env_path):
    with open(_env_path) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith('#') and '=' in _line:
                _k, _v = _line.split('=', 1)
                os.environ.setdefault(_k.strip(), _v.strip())

SUPABASE_URL = os.getenv('SUPABASE_URL')
SUPABASE_KEY = os.getenv('SUPABASE_KEY')
ADMIN_TOKEN = os.getenv('ADMIN_TOKEN')

if not (SUPABASE_URL and SUPABASE_KEY and ADMIN_TOKEN):
    raise RuntimeError('Missing SUPABASE_URL, SUPABASE_KEY, or ADMIN_TOKEN')

# Common headers for Supabase requests
HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=representation"
}

# Helper to call the admin endpoint on the local Flask server
def admin_create(payload):
    url = "http://localhost:5000/api/admin/create-family-student"
    headers = {**HEADERS, "X-Admin-Token": ADMIN_TOKEN}
    resp = requests.post(url, headers=headers, json=payload)
    resp.raise_for_status()
    return resp.json()

# Complete list of all families and solo students from the PEMS Academy register
families = [
    {"guardian_name": "Tuba Family", "fee": 2500, "students": [{"first_name": "Tuba", "class_level": "Class 8"}, {"first_name": "Talha", "class_level": "Prep"}]},
    {"guardian_name": "Khansa Family", "fee": 0, "students": [{"first_name": "Hamna", "class_level": "Class 3"}, {"first_name": "Hafsa", "class_level": "Class 1"}]},
    {"guardian_name": "Aiza Family", "fee": 8000, "students": [{"first_name": "Aiza", "class_level": "Class 9"}, {"first_name": "Saad", "class_level": "Class 8"}, {"first_name": "Abiha", "class_level": "Class 5"}, {"first_name": "Yashfa", "class_level": "Class 1"}]},
    {"guardian_name": "Saida Maryam Family", "fee": 5500, "students": [{"first_name": "Saida Maryam", "class_level": "Class 8"}, {"first_name": "Huzaifa", "class_level": "Class 5"}, {"first_name": "Hasan", "class_level": "Class 5"}]},
    {"guardian_name": "Iman Latif Family", "fee": 3000, "students": [{"first_name": "Iman Latif", "class_level": "Class 5"}, {"first_name": "Minahil", "class_level": "Prep"}]},
    {"guardian_name": "Noor Fatima Family", "fee": 4000, "students": [{"first_name": "Noor Fatima", "class_level": "Class 3"}, {"first_name": "Uzair", "class_level": "Class 1"}, {"first_name": "Tehreem", "class_level": "Nursery"}]},
    {"guardian_name": "FAJAR & MUNEEB Family", "fee": 4000, "students": [{"first_name": "Fajar", "class_level": "Class 6"}, {"first_name": "Muneeb", "class_level": "Class 7"}]},
    {"guardian_name": "ARSHIA & HAMNA Family", "fee": 3500, "students": [{"first_name": "Arshia", "class_level": "Class 6"}, {"first_name": "Hamna", "class_level": "Class 3"}]},
    {"guardian_name": "Bilal & Rafay Family", "fee": 4000, "students": [{"first_name": "Bilal", "class_level": "Class 5"}, {"first_name": "Rafay", "class_level": "Class 6"}]},
    {"guardian_name": "Aiza & Hamdan Family", "fee": 3000, "students": [{"first_name": "Aiza", "class_level": "Class 1"}, {"first_name": "Hamdan", "class_level": "Class 2"}]},
    {"guardian_name": "Maham & Saria Family", "fee": 5000, "custom_due_day": 20, "students": [{"first_name": "Maham", "class_level": "Class 7"}, {"first_name": "Saria", "class_level": "Class 9"}]},
    {"guardian_name": "Shafia & Touseef Family", "fee": 3500, "students": [{"first_name": "Shafia", "class_level": "Class 8"}, {"first_name": "Touseef", "class_level": "Class 7"}]},
    {"guardian_name": "Muhammad & Ume Hani Family", "fee": 2500, "custom_due_day": 15, "students": [{"first_name": "Muhammad", "class_level": "Class 3"}, {"first_name": "Ume Hani", "class_level": "Class 1"}]},
    {"guardian_name": "Bisma Family", "fee": 5000, "custom_due_day": 1, "students": [{"first_name": "Bisma", "class_level": "Class 10"}, {"first_name": "Ashmal", "class_level": "2nd Year"}]},
    {"guardian_name": "Zainab Farhan Family", "fee": 11000, "students": [{"first_name": "Fiza Farhan", "class_level": "Class 10"}, {"first_name": "Zainab Farhan", "class_level": "2nd Year"}]},
    {"guardian_name": "Umenas Family", "fee": 6000, "students": [{"first_name": "Umena Riaz", "class_level": "Class 10"}, {"first_name": "Anaya Fatima", "class_level": "Class 3"}, {"first_name": "Muhammad Ibrahim", "class_level": "Class 1"}]},
    {"guardian_name": "Aima's Family", "fee": 6000, "students": [{"first_name": "Ibrahim Zafar", "class_level": "Class 5"}, {"first_name": "Anna Zafar", "class_level": "Class 10"}]},
    {"guardian_name": "Zainab & Hamid Family", "fee": 0, "students": [{"first_name": "Zainab", "class_level": "Class 10"}, {"first_name": "Hamid", "class_level": "Nursery"}]},
    {"guardian_name": "Mahnoor Mushtaq's Family", "fee": 4500, "custom_due_day": 15, "students": [{"first_name": "Mahnoor Mushtaq", "class_level": "Class 9"}, {"first_name": "Zainab Mushtaq", "class_level": "Class 5"}]},
    {"guardian_name": "Hassan Shabir's Family", "fee": 4000, "students": [{"first_name": "Hassan Ali", "class_level": "Class 5"}, {"first_name": "Zainab", "class_level": "Class 1"}]},
    {"guardian_name": "Zoha's Family", "fee": 4000, "students": [{"first_name": "Zoha", "class_level": "Class 5"}, {"first_name": "Zakriya", "class_level": "Class 1"}, {"first_name": "Zaid", "class_level": "Nursery"}]},
    {"guardian_name": "Eshal Ayesha Family", "fee": 5000, "students": [{"first_name": "Eshal Fatima", "class_level": "Class 6"}, {"first_name": "Ayesha Iftikhar", "class_level": "Class 5"}, {"first_name": "Maheen", "class_level": "Class 2"}]},
    {"guardian_name": "Irha Faheera Family", "fee": 4000, "custom_due_day": 1, "students": [{"first_name": "Irha", "class_level": "Class 2"}, {"first_name": "Faheera", "class_level": "Class 4"}, {"first_name": "Hoorain", "class_level": "Nursery"}]},
    {"guardian_name": "Abdul Rehman's Family", "fee": 5500, "custom_due_day": 1, "students": [{"first_name": "Abdul Rehman", "class_level": "Class 4"}, {"first_name": "Amna", "class_level": "Class 4"}, {"first_name": "Zainab", "class_level": "Class 7"}]},

    {"guardian_name": "Naeem (solo)", "fee": 1500, "students": [{"first_name": "Naeem", "class_level": "Class 3", "fee": 1500}]},
    {"guardian_name": "Zainab Asad (solo)", "fee": 1500, "students": [{"first_name": "Zainab Asad", "class_level": "Class 3", "fee": 1500}]},
    {"guardian_name": "Zara (solo)", "fee": 2000, "students": [{"first_name": "Zara", "class_level": "Class 3", "fee": 2000}]},
    {"guardian_name": "Mehrul (solo)", "fee": 2500, "students": [{"first_name": "Mehrul", "class_level": "Class 9", "fee": 2500}]},
    {"guardian_name": "Hadi Munawwar (solo)", "fee": 1500, "students": [{"first_name": "Hadi Munawwar", "class_level": "Class 4", "fee": 1500}]},
    {"guardian_name": "Abdulwas (solo)", "fee": 2500, "students": [{"first_name": "Abdulwas", "class_level": "Class 6", "fee": 2500}]},
    {"guardian_name": "Momina (solo)", "fee": 2500, "students": [{"first_name": "Momina", "class_level": "Class 7", "fee": 2500}]},
    {"guardian_name": "Abu Sufyan (solo)", "fee": 1500, "students": [{"first_name": "Abu Sufyan", "class_level": "Class 6", "fee": 1500}]},
    {"guardian_name": "Fatma Irfan (solo)", "fee": 2000, "students": [{"first_name": "Fatma Irfan", "class_level": "Class 6", "fee": 2000}]},
    {"guardian_name": "Arooba (solo)", "fee": 2000, "students": [{"first_name": "Arooba", "class_level": "Class 6", "fee": 2000}]},
    {"guardian_name": "Ume Hani (solo)", "fee": 1500, "students": [{"first_name": "Ume Hani", "class_level": "Class 6", "fee": 1500}]},
    {"guardian_name": "Bariha (solo)", "fee": 2500, "students": [{"first_name": "Bariha", "class_level": "Class 8", "fee": 2500}]},
    {"guardian_name": "Zainab Shehbaz (solo)", "fee": 1500, "students": [{"first_name": "Zainab Shehbaz", "class_level": "Class 8", "fee": 1500}]},
    {"guardian_name": "Dua Fatima (solo)", "fee": 1500, "students": [{"first_name": "Dua Fatima", "class_level": "Class 2", "fee": 1500}]},
    {"guardian_name": "Aqsa (solo)", "fee": 1000, "students": [{"first_name": "Aqsa", "class_level": "Class 8", "fee": 1000}]},
    {"guardian_name": "Abdullah Bin Masood (solo)", "fee": 2000, "students": [{"first_name": "Abdullah Bin Masood", "class_level": "Class 6", "fee": 2000}]},
    {"guardian_name": "Amna Noor (solo)", "fee": 2000, "custom_due_day": 1, "students": [{"first_name": "Amna Noor", "class_level": "Class 5", "fee": 2000}]},
    {"guardian_name": "Noor Fatima Rafique (solo)", "fee": 2000, "students": [{"first_name": "Noor Fatima Rafique", "class_level": "Class 5", "fee": 2000}]}
]

print("Seeding families via admin endpoint...")

existing_names = set()
try:
    r_existing = requests.get(
        "http://localhost:5000/api/families",
        timeout=10,
    )
    r_existing.raise_for_status()
    existing_names = {fam.get("guardian_name") for fam in r_existing.json()}
except Exception as e:
    print(f"Warning: could not load existing families; seeding may duplicate entries: {e}")

for fam in families:
    if fam["guardian_name"] in existing_names:
        print(f"Skipped existing {fam['guardian_name']}")
        continue

    payload = {"guardian_name": fam["guardian_name"], "fee": fam["fee"], "students": fam["students"]}
    if "custom_due_day" in fam:
        payload["custom_due_day"] = fam["custom_due_day"]
    try:
        resp = admin_create(payload)
        print(f"Created {fam['guardian_name']} -> family_id: {resp.get('family_id')}, student_ids: {resp.get('student_ids')}")
    except Exception as e:
        print(f"Error creating {fam['guardian_name']}: {e}")

print("Seeding completed.")
