
import sqlite3
import json
from datetime import datetime
import uuid
import os

DB_PATH = "app.db"

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS interactions (
            interaction_id TEXT PRIMARY KEY,
            project_id TEXT,
            layer TEXT,
            user_id TEXT,
            action_type TEXT,
            content TEXT,
            screen_state TEXT,
            timestamp DATETIME
        )
    ''')
    conn.commit()
    conn.close()

# Initialize on module load or explicit call? 
# Explicit call is safer to avoid side effects on import.
# But for simplicity, we can call it when routes imports it if we want, 
# or just ensure it's called at app startup.

def log_interaction_sqlite(project_id, layer, user_id, action_type, content, screen_state=""):
    try:
        conn = get_db_connection()
        c = conn.cursor()
        
        interaction_id = str(uuid.uuid4())
        timestamp = datetime.utcnow().isoformat()
        
        # Ensure content is stringified if dict
        content_str = json.dumps(content) if isinstance(content, (dict, list)) else content
        
        c.execute('''
            INSERT INTO interactions (interaction_id, project_id, layer, user_id, action_type, content, screen_state, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (interaction_id, project_id, layer, user_id, action_type, content_str, screen_state, timestamp))
        
        conn.commit()
        conn.close()
        return interaction_id
    except Exception as e:
        print(f"SQLite Logging Error: {e}")
        return None

def get_project_history(project_id, layer):
    conn = get_db_connection()
    c = conn.cursor()
    
    # Select specific types of interactions that are relevant for history
    # Typically user chats and execution snapshots
    c.execute('''
        SELECT * FROM interactions 
        WHERE project_id = ? AND layer = ? 
        ORDER BY timestamp ASC
    ''', (project_id, layer))
    
    rows = c.fetchall()
    conn.close()
    
    history = []
    for row in rows:
        try:
            content_obj = json.loads(row['content'])
        except:
            content_obj = row['content']
            
        history.append({
            "interaction_id": row['interaction_id'],
            "project_id": row['project_id'],
            "layer": row['layer'],
            "user_id": row['user_id'],
            "action_type": row['action_type'],
            "content": content_obj,
            "screen_state": row['screen_state'],
            "timestamp": row['timestamp']
        })
    return history

def clear_project_history(project_id, layer):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("""
        DELETE FROM interactions 
        WHERE project_id = ? AND layer = ?
    """, (project_id, layer))
    conn.commit()
    conn.close()

def delete_interaction(interaction_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("DELETE FROM interactions WHERE interaction_id = ?", (interaction_id,))
    conn.commit()
    conn.close()

def update_interaction(interaction_id, new_content, new_screen_state):
    conn = get_db_connection()
    c = conn.cursor()
    
    # Ensure content is stringified
    content_str = json.dumps(new_content) if isinstance(new_content, (dict, list)) else new_content
    
    c.execute("""
        UPDATE interactions 
        SET content = ?, screen_state = ?
        WHERE interaction_id = ?
    """, (content_str, new_screen_state, interaction_id))
    conn.commit()
    conn.close()

# --- Prompt Library Functions ---
from difflib import SequenceMatcher

def init_prompt_library():
    conn = get_db_connection()
    c = conn.cursor()
    
    # Create table if not exists with new schema
    c.execute('''
        CREATE TABLE IF NOT EXISTS prompt_library (
            id TEXT PRIMARY KEY,
            project_id TEXT,
            prompt_text TEXT,
            sql_script TEXT,
            ai_response TEXT,
            created_at DATETIME
        )
    ''')
    
    # Migration: Check if ai_response exists, if not add it
    try:
        c.execute("SELECT ai_response FROM prompt_library LIMIT 1")
    except sqlite3.OperationalError:
        print("Migrating prompt_library: Adding ai_response column")
        c.execute("ALTER TABLE prompt_library ADD COLUMN ai_response TEXT")
        
    conn.commit()
    conn.close()

# Call this to ensure table exists (idempotent)
init_prompt_library()

def add_prompt_to_library(project_id, prompt_text, sql_script, ai_response):
    try:
        conn = get_db_connection()
        c = conn.cursor()
        prompt_id = str(uuid.uuid4())
        created_at = datetime.utcnow().isoformat()
        c.execute('''
            INSERT INTO prompt_library (id, project_id, prompt_text, sql_script, ai_response, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (prompt_id, project_id, prompt_text, sql_script, ai_response, created_at))
        conn.commit()
        conn.close()
        return prompt_id
    except Exception as e:
        print(f"Error adding prompt: {e}")
        return None

def get_project_prompts(project_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT * FROM prompt_library 
        WHERE project_id = ? 
        ORDER BY created_at DESC
    ''', (project_id,))
    rows = c.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def delete_prompt(prompt_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("DELETE FROM prompt_library WHERE id = ?", (prompt_id,))
    conn.commit()
    conn.close()

def find_similar_prompts(project_id, user_prompt, threshold=0.6):
    """
    Returns a list of dicts: { 'prompt': ..., 'script': ..., 'ai_response': ..., 'score': ... }
    """
    prompts = get_project_prompts(project_id)
    results = []
    
    for p in prompts:
        score = SequenceMatcher(None, user_prompt.lower().strip(), p['prompt_text'].lower().strip()).ratio()
        if score >= threshold:
            results.append({
                "prompt": p['prompt_text'],
                "script": p['sql_script'],
                "ai_response": p.get('ai_response', '') or '',
                "score": score
            })
            
    # Sort by score desc
    return sorted(results, key=lambda x: x['score'], reverse=True)
