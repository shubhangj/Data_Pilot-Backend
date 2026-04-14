
import requests
import sys

BASE_URL = "http://localhost:8000"

def get_token(email, password):
    resp = requests.post(f"{BASE_URL}/token", data={"username": email, "password": password})
    if resp.status_code != 200:
        print(f"Login failed for {email}: {resp.text}")
        return None
    return resp.json()["access_token"]

def verify_rbac():
    print("--- 1. Login as Product Owner ---")
    owner_token = get_token("admin@datapilot.com", "password123")
    if not owner_token:
        print("FAIL: Could not login as admin")
        return

    print("--- 2. Create Data Analyst User ---")
    analyst_email = "analyst@test.com"
    pwd = "password123"
    
    # Check if exists or just try to create (will fail if exists, which is fine)
    headers = {"Authorization": f"Bearer {owner_token}"}
    create_resp = requests.post(f"{BASE_URL}/api/admin/users", json={
        "email": analyst_email,
        "password": pwd,
        "role": "Data Analyst"
    }, headers=headers)
    
    if create_resp.status_code == 200:
        print("User created.")
    elif "Email already registered" in create_resp.text:
        print("User already exists, proceeding.")
    else:
        print(f"FAIL: Could not create user: {create_resp.text}")
        return

    print("--- 3. Login as Data Analyst ---")
    analyst_token = get_token(analyst_email, pwd)
    if not analyst_token:
        print("FAIL: Could not login as analyst")
        return

    # Create a dummy project for testing (as Admin, then add analyst? Or Analyst creates? Analyst can create projects?)
    # Implementation doesn't RESTRICT project creation by role, so Analyst might be able to create project.
    # Let's try to create a project as Analyst.
    print("--- 4. Analyst Creates Project ---")
    analyst_headers = {"Authorization": f"Bearer {analyst_token}"}
    proj_resp = requests.post(f"{BASE_URL}/api/projects", json={"name": "AnalystProject"}, headers=analyst_headers)
    if proj_resp.status_code == 200:
        pid = proj_resp.json()["project_id"]
        print(f"Project created: {pid}")
    elif "already exists" in proj_resp.text:
        pid = "analystproject"
        print("Project already exists.")
    else:
        print(f"FAIL: Analyst failed to create project: {proj_resp.text}")
        # Use existing if possible?
        return

    print("--- 5. Test Forbidden Query (CREATE TABLE) ---")
    ddl_query = "CREATE TABLE `project.dataset.table` (id INT64)"
    run_resp = requests.post(f"{BASE_URL}/api/projects/{pid}/run_script", json={"script": ddl_query}, headers=analyst_headers)
    
    if run_resp.status_code == 403:
        print("SUCCESS: Analyst was blocked from running DDL.")
    else:
        print(f"FAIL: Analyst was allowed to run DDL! Status: {run_resp.status_code} {run_resp.text}")

    print("--- 6. Test Allowed Query (SELECT) ---")
    select_query = "SELECT 1"
    run_resp = requests.post(f"{BASE_URL}/api/projects/{pid}/run_script", json={"script": select_query}, headers=analyst_headers)
    
    if run_resp.status_code == 200:
        print("SUCCESS: Analyst could run SELECT.")
    else:
        print(f"FAIL: Analyst blocked from SELECT? {run_resp.text}")

if __name__ == "__main__":
    verify_rbac()
