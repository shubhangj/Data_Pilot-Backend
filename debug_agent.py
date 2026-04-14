from agent import VisualizationAgent
import traceback
from dotenv import load_dotenv

load_dotenv()

try:
    print("Initializing VisualizationAgent...")
    agent = VisualizationAgent(project_id="demo_project", layer="master", user_role="Data Analyst")
    print("Agent Initialized.")
    
    print("Running Agent...")
    response = agent.run("Tell all resources")
    print("\n--- RESPONSE ---")
    print(response)
    print("--- END RESPONSE ---")

except Exception:
    traceback.print_exc()
