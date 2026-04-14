
import requests
import uuid
import time
from datetime import datetime

API_URL = "http://127.0.0.1:8000"

def get_token(email, password):
    resp = requests.post(f"{API_URL}/token", data={"username": email, "password": password})
    if resp.status_code != 200:
        print(f"Login failed for {email}: {resp.text}")
        return None
    return resp.json()["access_token"]

def create_user_if_not_exists(email, password, role, admin_token=None):
    # Try login first
    token = get_token(email, password)
    if token:
        print(f"User {email} already exists.")
        return token
        
    print(f"Creating user {email}...")
    # If we have admin token, use admin API? Or just signup endpoint?
    # Signup endpoint allows specifying role if logic permits, or defaults to Analyst.
    # Our updated Signup logic:
    # `role = user_in.role if user_in.role in valid_roles else ROLE_DATA_ANALYST`
    # So we can use signup to create specified roles.
    
    resp = requests.post(f"{API_URL}/signup", json={"email": email, "password": password, "role": role})
    if resp.status_code == 200:
        return get_token(email, password)
    else:
        # Maybe it failed because user exists but password diff?
        if "already registered" in resp.text:
             return get_token(email, password)
        print(f"Signup failed: {resp.text}")
        return None

def run_verification():
    print("--- Starting Approval Workflow Verification ---")
    
    # 1. Setup Users
    owner_token = create_user_if_not_exists("admin@datapilot.com", "password123", "Product Owner")
    engineer_token = create_user_if_not_exists("eng_v3@test.com", "pass123", "Data Engineer")
    
    if not owner_token or not engineer_token:
        print("Failed to setup users.")
        return

    # 2. Create Project (as Owner)
    unique_proj = f"verif_proj_{int(time.time())}"
    headers_owner = {"Authorization": f"Bearer {owner_token}"}
    
    print(f"Creating project {unique_proj}...")
    resp = requests.post(f"{API_URL}/api/projects", json={"name": unique_proj}, headers=headers_owner)
    if resp.status_code != 200:
        print(f"Project creation failed: {resp.text}")
        return
    project_id = resp.json()["project_id"]
    
    # 3. Engineer Submits DDL Request
    # Use fully qualified name with UUID (project_id)
    safe_pid = project_id.replace("-", "_")
    gcp_project = "gap-analysis-464608"
    ddl_script = f"CREATE TABLE `{gcp_project}.v3_proj_{safe_pid}_source.test_approval_{int(time.time())}` (id INT64, name STRING)"
    
    # DDL script definition finalized above.
    headers_eng = {"Authorization": f"Bearer {engineer_token}"}
    
    print("Engineer submitting DDL request...")
    resp = requests.post(
        f"{API_URL}/api/projects/{project_id}/approval-requests", 
        json={"script_content": ddl_script}, 
        headers=headers_eng
    )
    if resp.status_code != 200:
        print(f"Submission failed: {resp.text}")
        return
    
    req_id = resp.json()["request_id"]
    print(f"Request submitted. ID: {req_id}")
    
    # 4. Owner Lists Requests
    print("Owner listing pending requests...")
    resp = requests.get(f"{API_URL}/api/projects/{project_id}/approval-requests?status=PENDING", headers=headers_owner)
    requests_list = resp.json()
    
    found = False
    for r in requests_list:
        if r["request_id"] == req_id:
            found = True
            print(f"Found pending request: {r['script_content']}")
            break
    
    if not found:
        print("Request not found in pending list.")
        return

    # 5. Owner Approves Request
    print("Owner approving request...")
    resp = requests.post(
        f"{API_URL}/api/projects/{project_id}/approval-requests/{req_id}/review",
        json={"action": "APPROVE", "comment": "Looks good"},
        headers=headers_owner
    )
    
    if resp.status_code == 200:
        print("Approval Success!")
        print(resp.json())
    else:
        print(f"Approval Failed: {resp.text}")
        return

    # 6. Verify Asset Exists (Resource created)
    # The Approval execution should register the table in 'resources'
    # We can check via /api/projects/{id}/assets
    print("Verifying asset creation...")
    time.sleep(2) # Give BQ a moment (though it awaited result)
    
    resp = requests.get(f"{API_URL}/api/projects/{project_id}/assets", headers=headers_owner)
    assets = resp.json()
    
    table_created = False
    for a in assets:
        if "test_approval" in a["resource_id"]:
            table_created = True
            print(f"Asset Verified: {a['resource_id']} in layer {a['layer']}")
            break
            
    # 7. Verification of Asset Sync (Drift Detection)
    print("--- Testing Drift Detection ---")
    
    # Strategy: Create a "Dark Table" directly in BigQuery that the system doesn't know about.
    # We use the DDL execution via run_script but normally that auto-registers.
    # So we need to create it using a client outside the system or manipulate the system.
    # But we don't have a separate client setup easily here without deps.
    # HACK: Use `run_script` with a query that `run_script` logic fails to parse as a specific destination, 
    # OR usage `CREATE TABLE ... OPTIONS(...)` which might bypass regex if any?
    # NO, `run_script` relies on `job.destination` property from BigQuery Job. That is robust.
    
    # Alternative:
    # Use `run_script` to create a table. It gets registered.
    # Then use `run_script` to DELETE the row from `resources`... 
    # BUT that failed due to Streaming Buffer.
    
    # Solution:
    # Use DML INSERT for `resources` table in the backend so it's not Streaming Buffer locked?
    # Currently `confirm_upload` and others use `load_table_from_json` or `insert_rows_json`.
    # `insert_rows_json` = Streaming.
    
    # Let's bypass the deletion test.
    # Let's try to create a table via a RAW query in `run_script` that uses `EXECUTE IMMEDIATE`?
    # BQ Job Destination might catch it?
    
    # Let's try to use the `bq_client` from the backend import (we are in backend dir).
    # Since we are running the script locally in the same env.
    try:
        from bigquery_client import bq_client
        if not bq_client.client:
            bq_client.get_client()
            
        # Create Dark Table
        safe_pid = project_id.replace("-", "_")
        gcp_project = "gap-analysis-464608"
        table_id = f"test_drift_{int(time.time())}"
        dataset_id = f"v3_proj_{safe_pid}_source"
        full_table_id = f"{gcp_project}.{dataset_id}.{table_id}"
        
        print(f"Creating Dark Table directly via BQ Client: {full_table_id}")
        q_create = f"CREATE TABLE `{full_table_id}` (id INT64, hidden STRING)"
        bq_client.client.query(q_create).result()
        
        print("Dark Table created. Waiting for consistency...")
        time.sleep(5)
        
        # Now Sync
        resp = requests.post(f"{API_URL}/api/projects/{project_id}/sync_assets", headers=headers_owner)
        if resp.status_code == 200:
            data = resp.json()
            print(f"Sync Result: {data}")
            if data['discovered'] > 0:
                 # Check if our table is in details
                 found_drift = False
                 for d in data['details']:
                     if table_id in d['resource_id']:
                         found_drift = True
                         break
                 if found_drift:
                    print(f"--- DRIFT DETECTION PASSED: Found {table_id} ---")
                 else:
                    print("--- DRIFT DETECTION FAILED: specific table not found ---")
            else:
                 print("--- DRIFT DETECTION FAILED: Discovered 0 ---")
        else:
             print(f"Sync Failed: {resp.text}")

    except ImportError:
        print("Could not import backend client for verification. Skipping.")
    except Exception as e:
        print(f"Drift verification error: {e}")


if __name__ == "__main__":
    run_verification()
