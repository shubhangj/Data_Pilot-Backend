import requests
import sys

def test_chat():
    try:
        # 1. Login
        login_resp = requests.post("http://localhost:8000/token", data={"username": "test@example.com", "password": "password"})
        if login_resp.status_code != 200:
            print(f"Login Failed: {login_resp.text}")
            return
        
        token = login_resp.json()["access_token"]
        print(f"Logged in. Token: {token[:10]}...")
        headers = {"Authorization": f"Bearer {token}"}
        
        # 2. Test Run Script
        project_id = "bd579ad4-4cba-44b8-8e11-ca21926bf7b0"
        print(f"\n--- Testing Run Script ({project_id}) ---")
        script_payload = {"script": "SELECT 1 as test_col"}
        run_resp = requests.post(f"http://localhost:8000/api/projects/{project_id}/run_script", json=script_payload, headers=headers)
        print(f"Run Script Status: {run_resp.status_code}")
        if run_resp.status_code == 200:
             print(f"Result: {run_resp.json()}")
        else:
             print(f"Error: {run_resp.text}")

        # 3. Test Agent with Context
        print("\n--- Testing Agent with Script Context ---")
        chat_payload = {
            "message": "What does my script do?", 
            "project_id": project_id, 
            "layer": "mda",
            "script_content": "SELECT * FROM my_table WHERE date > '2024-01-01'"
        }
        chat_resp = requests.post("http://localhost:8000/api/chat", json=chat_payload, headers=headers)
        print(f"Chat Status: {chat_resp.status_code}")
        if chat_resp.status_code == 200:
            print(f"Chat Reply: {chat_resp.json()}")

        # Original 2. Chat (now 4. Chat)
        print("\n--- Testing Basic Chat ---")
        chat_payload = {
            "message": "List tables",
            "project_id": "test-project",
            "layer": "mda"
        }
        resp = requests.post("http://localhost:8000/api/chat", json=chat_payload, headers=headers)
        print(f"Chat Status: {resp.status_code}")
        print(f"Chat Reply: {resp.json()}")

    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    test_chat()
