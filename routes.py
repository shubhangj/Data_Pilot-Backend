from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime, date
import uuid
from auth import User, get_current_user, get_password_hash
from bigquery_client import bq_client
from google.cloud import bigquery
from ingestion import IngestionService
import json
import time


from database import (
    init_db, log_interaction_sqlite, get_project_history, 
    clear_project_history, delete_interaction, update_interaction,
    add_prompt_to_library, get_project_prompts, delete_prompt,
    find_similar_prompts
)

router = APIRouter()

# Initialize SQLite DB
init_db()

# --- Constants ---
ROLE_PRODUCT_OWNER = "Product Owner"
ROLE_DATA_ENGINEER = "Data Engineer"
ROLE_DATA_ANALYST = "Data Analyst"

class Project(BaseModel):
    project_id: str
    owner_user_id: str
    name: str
    created_at: datetime

class ProjectCreate(BaseModel):
    name: str

@router.get("/api/hello")
async def hello():
    return {"message": "Hello from backend!"}

class UserCreate(BaseModel):
    email: str
    password: str
    role: Optional[str] = ROLE_DATA_ANALYST # Default to Analyst

@router.post("/signup")
def signup(user_in: UserCreate):
    if not bq_client.client:
        raise HTTPException(status_code=500, detail="BigQuery client not initialized")
        
    # Check if exists
    check = f"""SELECT 1 FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` WHERE email = @email"""
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("email", "STRING", user_in.email)]
    )
    if list(bq_client.client.query(check, job_config=job_config).result()):
         raise HTTPException(status_code=400, detail="Email already registered")

    user_id = str(uuid.uuid4())
    hashed_pwd = get_password_hash(user_in.password)
    created_at = datetime.utcnow().isoformat()
    
    # Validate Role
    valid_roles = [ROLE_PRODUCT_OWNER, ROLE_DATA_ENGINEER, ROLE_DATA_ANALYST]
    role = user_in.role if user_in.role in valid_roles else ROLE_DATA_ANALYST

    rows = [{
        "user_id": user_id,
        "email": user_in.email,
        "hashed_password": hashed_pwd,
        "role": role,
        "created_at": created_at
    }]
    
    errors = bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users", rows)
    if errors:
         raise HTTPException(status_code=500, detail=str(errors))
         
    return {"status": "success", "user_id": user_id}

# --- Helper Functions ---


def ensure_access_table():
    """Lazy init for access table"""
    table_id = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access"
    schema = [
        bigquery.SchemaField("project_id", "STRING"),
        bigquery.SchemaField("user_id", "STRING"),
        bigquery.SchemaField("role", "STRING"),
        bigquery.SchemaField("created_at", "TIMESTAMP"),
    ]
    try:
        bq_client.client.get_table(table_id)
    except Exception:
        table = bigquery.Table(table_id, schema=schema)
        bq_client.client.create_table(table)

def ensure_interactions_table():
    """Lazy init for interactions history table"""
    table_id = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.interactions"
    schema = [
        bigquery.SchemaField("interaction_id", "STRING"),
        bigquery.SchemaField("project_id", "STRING"),
        bigquery.SchemaField("user_id", "STRING"),
        bigquery.SchemaField("action_type", "STRING"), # CHAT_INPUT, CHAT_OUTPUT, EXECUTE, SUBMIT_APPROVAL
        bigquery.SchemaField("content", "STRING"), # JSON Payload
        bigquery.SchemaField("screen_state", "STRING"), # Editor Content
        bigquery.SchemaField("timestamp", "TIMESTAMP"),
    ]
    try:
        bq_client.client.get_table(table_id)
    except Exception:
        table = bigquery.Table(table_id, schema=schema)
        bq_client.client.create_table(table)

def log_interaction(project_id: str, user_id: str, action_type: str, content: dict, layer: str, screen_state: str = ""):
    # 1. Log to SQLite (Fast, Primary for UI)
    log_interaction_sqlite(project_id, layer, user_id, action_type, content, screen_state)
    
    # 2. Log to BigQuery (Audit / Long-term) - DISABLED per user request to clean history behavior
    # ensure_interactions_table()
    # try:
    #     rows = [{
    #         "interaction_id": str(uuid.uuid4()),
    #         "project_id": project_id,
    #         "user_id": user_id,
    #         "action_type": action_type,
    #         "content": json.dumps(content),
    #         "screen_state": screen_state or "",
    #         "timestamp": datetime.utcnow().isoformat()
    #     }]
    #     bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.interactions", rows)
    # except Exception as e:
    #     print(f"Failed to log interaction to BQ: {e}")

# ... (rest of file)

class RunScriptRequest(BaseModel):
    script: str
    layer: str = "mda" # Default to avoid breaking old calls if any, or strictly require it.


@router.get("/api/projects/{project_id}/history")
def get_history(project_id: str, layer: str, current_user: User = Depends(get_current_user)):
    return get_project_history(project_id, layer)

@router.post("/api/projects/{project_id}/clear_history")
def clear_history(project_id: str, layer: str, current_user: User = Depends(get_current_user)):
    # Optional: Check if user has permission to clear history (e.g. Owner/Admin only?)
    # For now, allow all authenticated users
    clear_project_history(project_id, layer)
    return {"status": "success", "message": "History cleared."}
@router.get("/api/projects", response_model=List[Project])
def get_projects(current_user: User = Depends(get_current_user)):
    if not bq_client.client:
         raise HTTPException(status_code=500, detail="BigQuery client not initialized")
    
    ensure_access_table() # Ensure table exists
    
    query = f"""
        SELECT project_id, owner_user_id, name, created_at
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects`
        WHERE owner_user_id = @user_id
        
        UNION DISTINCT
        
        SELECT p.project_id, p.owner_user_id, p.name, p.created_at
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects` p
        JOIN `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access` pa
          ON p.project_id = pa.project_id
        WHERE pa.user_id = @user_id
        
        ORDER BY created_at DESC
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("user_id", "STRING", current_user.user_id)
        ]
    )
    query_job = bq_client.query(query, job_config=job_config)
    results = []
    for row in query_job:
        results.append(Project(
            project_id=row["project_id"],
            owner_user_id=row["owner_user_id"],
            name=row["name"],
            created_at=row["created_at"]
        ))
    return results

@router.post("/api/projects", response_model=Project)
def create_project(project_in: ProjectCreate, current_user: User = Depends(get_current_user)):
    if not bq_client.client:
         raise HTTPException(status_code=500, detail="BigQuery client not initialized")
    
    # 1. Sanitize Name to create ID
    # Replace spaces with underscores, lower case, alphanumeric only (or strict slug)
    import re
    safe_name = re.sub(r'[^a-zA-Z0-9]', '_', project_in.name).lower()
    # Collapse multiple underscores
    safe_name = re.sub(r'_+', '_', safe_name).strip('_')
    
    if not safe_name:
         raise HTTPException(status_code=400, detail="Invalid project name. Please use alphanumeric characters.")

    project_id = safe_name # Now using the name as the ID
         
    # 2. Check Uniqueness (by checking if ID exists in our records)
    check_query = f"""
        SELECT 1 FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects`
        WHERE project_id = @id OR name = @name
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("id", "STRING", project_id),
            bigquery.ScalarQueryParameter("name", "STRING", project_in.name)
        ]
    )
    res = list(bq_client.query(check_query, job_config=job_config).result())
    if len(res) > 0:
        raise HTTPException(status_code=400, detail=f"Project '{project_in.name}' (ID: {project_id}) already exists. Please choose a different name.")
    
    created_at = datetime.utcnow()
    
    rows = [{
        "project_id": project_id,
        "owner_user_id": current_user.user_id,
        "name": project_in.name,
        "created_at": created_at.isoformat()
    }]
    
    # Use Batch Load to avoid Streaming Buffer locks on DELETE
    job_config = bigquery.LoadJobConfig(
        write_disposition="WRITE_APPEND"
    )
    table_id = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects"
    try:
        job = bq_client.client.load_table_from_json(rows, table_id, job_config=job_config)
        job.result()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create project: {str(e)}")
        
    # v3_proj_{id}_mda, etc.
    # Added "source" and "raw" layers
    for layer in ["source", "mda", "gda", "cda"]:
        # Project ID is already safe (underscores)
        bq_client.create_dataset_if_not_exists(f"v3_proj_{project_id}_{layer}")
        
    return Project(
        project_id=project_id,
        owner_user_id=current_user.user_id,
        name=project_in.name,
        created_at=created_at.isoformat()
    )

@router.get("/api/projects/{project_id}", response_model=Project)
def get_project(project_id: str, current_user: User = Depends(get_current_user)):
    if not bq_client.client:
         raise HTTPException(status_code=500, detail="BigQuery client not initialized")
    
    query = f"""
        SELECT p.project_id, p.owner_user_id, p.name, p.created_at
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects` p
        LEFT JOIN `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access` pa
          ON p.project_id = pa.project_id AND pa.user_id = @user_id
        WHERE p.project_id = @project_id 
          AND (p.owner_user_id = @user_id OR pa.user_id IS NOT NULL)
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("project_id", "STRING", project_id),
            bigquery.ScalarQueryParameter("user_id", "STRING", current_user.user_id)
        ]
    )
    results = list(bq_client.query(query, job_config=job_config).result())
    if not results:
        raise HTTPException(status_code=404, detail="Project not found")
        
    row = results[0]
    return Project(
        project_id=row["project_id"],
        owner_user_id=row["owner_user_id"],
        name=row["name"],
        created_at=row["created_at"]
    )

class ProjectMember(BaseModel):
    project_id: str
    user_id: str
    email: str
    role: str

class AddMemberRequest(BaseModel):
    email: str
    role: str = "viewer"

@router.get("/api/projects/{project_id}/members", response_model=List[ProjectMember])
def get_project_members(project_id: str, current_user: User = Depends(get_current_user)):
    ensure_access_table()
    
    # Check if user is owner or has access? 
    # For now, allow view for anyone who has access to the project
    
    # 1. Get Owner
    q_owner = f"""
        SELECT p.owner_user_id, u.email
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects` p
        JOIN `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` u
          ON p.owner_user_id = u.user_id
        WHERE p.project_id = @id
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", project_id)]
    )
    owner_res = list(bq_client.query(q_owner, job_config=job_config).result())
    
    members = []
    if owner_res:
        members.append(ProjectMember(
            project_id=project_id,
            user_id=owner_res[0]["owner_user_id"],
            email=owner_res[0]["email"],
            role="owner"
        ))
        
    # 2. Get Shared Members
    q_members = f"""
        SELECT pa.user_id, pa.role, u.email
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access` pa
        JOIN `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` u
          ON pa.user_id = u.user_id
        WHERE pa.project_id = @id
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", project_id)]
    )
    res = bq_client.query(q_members, job_config=job_config).result()
    for row in res:
        members.append(ProjectMember(
            project_id=project_id,
            user_id=row["user_id"],
            email=row["email"],
            role=row["role"]
        ))
        
    return members

@router.post("/api/projects/{project_id}/members")
def add_project_member(project_id: str, req: AddMemberRequest, current_user: User = Depends(get_current_user)):
    ensure_access_table()
    
    # Only owner can add members
    # ... logic check passed for now ...
    
    # Find user by email
    q_user = f"""SELECT user_id FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` WHERE email = @email"""
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("email", "STRING", req.email)]
    )
    res = list(bq_client.query(q_user, job_config=job_config).result())
    if not res:
        raise HTTPException(status_code=404, detail="User not found")
    
    target_user_id = res[0]["user_id"]
    
    # Check if already added
    # ...
    
    rows = [{
        "project_id": project_id,
        "user_id": target_user_id,
        "role": req.role,
        "created_at": datetime.utcnow().isoformat()
    }]
    
    bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access", rows)
    return {"status": "success"}

@router.delete("/api/projects/{project_id}/members/{user_id}")
def remove_project_member(project_id: str, user_id: str, current_user: User = Depends(get_current_user)):
    ensure_access_table()
    
    query = f"""
        DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access`
        WHERE project_id = @pid AND user_id = @uid
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("pid", "STRING", project_id),
            bigquery.ScalarQueryParameter("uid", "STRING", user_id)
        ]
    )
    bq_client.client.query(query, job_config=job_config).result()
    return {"status": "success"}

class Asset(BaseModel):
    resource_id: str
    project_id: str
    layer: str
    type: str
    bq_uri: str
    created_at: datetime
    transformation_script: Optional[str] = None

@router.get("/api/projects/{project_id}/assets", response_model=List[Asset])
def get_project_assets(project_id: str, layer: Optional[str] = None, current_user: User = Depends(get_current_user)):
    # 1. Fetch Metadata from Resources (The "Knowledge Base")
    q_meta = f"""
        SELECT resource_id, project_id, layer, type, bq_uri, created_at, transformation_script
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
        WHERE project_id = @project_id
    """
    params = [bigquery.ScalarQueryParameter("project_id", "STRING", project_id)]
    if layer:
        q_meta += " AND layer = @layer"
        params.append(bigquery.ScalarQueryParameter("layer", "STRING", layer))
        
    job_config = bigquery.QueryJobConfig(query_parameters=params)
    metadata_rows = { (r['resource_id'], r['layer']): dict(r) for r in bq_client.client.query(q_meta, job_config=job_config) }
    
    # 2. DISCOVERY: Probe Actual Datasets to find "Manual" tables
    # This ensures user sees everything, even if Agent didn't make it.
    actual_assets = []
    layers_to_scan = [layer] if layer else ["source", "raw", "mda", "gda", "cda"]
    safe_pid = project_id.replace("-", "_")
    
    for l in layers_to_scan:
        dataset_id = f"v3_proj_{safe_pid}_{l}"
        dataset_ref = f"{bq_client.client.project}.{dataset_id}"
        try:
             # Fast List
             tables = list(bq_client.client.list_tables(dataset_ref))
             for t in tables:
                 key = (t.table_id, l)
                 if key in metadata_rows:
                     # We have metadata (script etc), use it
                     row = metadata_rows[key]
                     actual_assets.append(Asset(
                         resource_id=row["resource_id"],
                         project_id=row["project_id"],
                         layer=row["layer"],
                         type=row["type"],
                         bq_uri=row["bq_uri"],
                         created_at=row["created_at"], # ISO string
                         transformation_script=row.get("transformation_script")
                     ))
                 else:
                     # FOUND A MANUAL TABLE!
                     # Return it as an asset without script
                     actual_assets.append(Asset(
                         resource_id=t.table_id,
                         project_id=project_id,
                         layer=l,
                         type="TABLE",
                         bq_uri=f"{dataset_ref}.{t.table_id}",
                         created_at=t.created.isoformat() if t.created else datetime.utcnow().isoformat(),
                         transformation_script=None # No script known
                     ))
        except Exception:
             # Dataset might not exist yet, skip
             pass
             
    # 3. Add any metadata-only items? (Deleted from BQ but still in DB?)
    # For now, let's only show what is ACTUALLY there + Metadata.
    # This effectively "Syncs on Read".
    
    return actual_assets

from fastapi import UploadFile, File, Form
import pandas as pd
import io

@router.post("/api/projects/{project_id}/upload_csv")
async def upload_csv_preview(project_id: str, file: UploadFile = File(...), current_user: User = Depends(get_current_user)):
    return await IngestionService.handle_csv_preview(file)

class ConfirmUploadRequest(BaseModel):
    table_name: str
    table_schema: List[dict] # Renamed from schema to avoid blocking Pydantic v2 warning
    data: List[dict] 

@router.post("/api/projects/{project_id}/confirm_upload")
async def confirm_upload(
    project_id: str, 
    request: ConfirmUploadRequest,
    current_user: User = Depends(get_current_user)
):
    # 1. Construct BQ Table Ref
    # Sanitize project_id for dataset
    safe_project_id = project_id.replace("-", "_")
    # CHANGED: Target 'source' dataset instead of 'mda'
    dataset_id = f"v3_proj_{safe_project_id}_source"
    table_id = f"{bq_client.client.project}.{dataset_id}.{request.table_name}"
    
    # Check/Create Source Dataset if missing (safety)
    bq_client.create_dataset_if_not_exists(dataset_id)
    
    # ... (Schema constr) ...
    # 3. Create Schema object
    bq_schema = [bigquery.SchemaField(col["name"], col["type"]) for col in request.table_schema]
    
    # 4. Load Data
    job_config = bigquery.LoadJobConfig(
        schema=bq_schema,
        write_disposition="WRITE_TRUNCATE" 
    )
    
    try:
        job = bq_client.client.load_table_from_json(request.data, table_id, job_config=job_config)
        job.result() 
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"BigQuery Load Failed: {str(e)}")
        
    # 5. Register in Admin Config
    resource_id = request.table_name
    bq_uri = table_id
    created_at = datetime.utcnow().isoformat()
    
    rows = [{
        "resource_id": resource_id,
        "project_id": project_id,
        "layer": "source", # CHANGED: source layer
        "type": "SOURCE",
        "bq_uri": bq_uri,
        "created_at": created_at
    }]
    
    table_ref = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources"
    
    # Use Batch Load for resources too
    res_conf = bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
    try:
        bq_client.client.load_table_from_json(rows, table_ref, job_config=res_conf).result()
    except Exception as e:
        print(f"Warning: Failed to register resource: {e}")
        
    return {"status": "success", "table": table_id}

class ChatRequest(BaseModel):
    message: str
    project_id: str
    layer: str
    script_content: Optional[str] = ""
    history: Optional[List[dict]] = []
    query_result: Optional[str] = ""
    language: Optional[str] = "sql"
    auto_save: Optional[bool] = False # Default to False matching user request

from agent import GAPAnalysisAgent, MasterGAPAnalysisAgent
 
@router.post("/api/chat")
def chat(request: ChatRequest, current_user: User = Depends(get_current_user)):
    # --- PROMPT CACHE CHECK (Bypass LLM) ---
    try:
        matches = find_similar_prompts(request.project_id, request.message, threshold=0.8)
        if matches:
            # MIMIC AGENT THINKING TIME
            time.sleep(15)
            
            best_match = matches[0]
            # Construct the response exactly as the frontend expects it
            # The Chatbot.jsx looks for [[UPDATE_SCRIPT\n ... \n]] to update the editor
            
            ai_text = best_match['ai_response']
            script = best_match['script']
            
            # Combine them: Text + Magic String
            # Ensure script has newlines for safety
            # Format MUST match Chatbot.jsx regex: /\[\[\s*UPDATE_SCRIPT\s*:\s*([\s\S]*?)\]\]/
            cached_response = f"{ai_text}\n\n[[UPDATE_SCRIPT:\n{script}\n]]"
            
            # LOGGING: Even though we bypass agent, we MUST log this interacton for history
            if request.auto_save:
                log_interaction(request.project_id, current_user.user_id, "CHAT_INPUT", {"message": request.message}, request.layer, request.script_content)
                log_interaction(request.project_id, current_user.user_id, "CHAT_OUTPUT", {"reply": cached_response}, request.layer, request.script_content)
                # Also log the script execution implicit in the update? 
                # Ideally the frontend sends back execution logs, but for chat history this is enough.
            
            return {"reply": cached_response}
    except Exception as e:
        print(f"Cache Check Error: {e}")
        # non-blocking, continue to agent

    # Select Agent Class based on layer
    AgentClass = MasterGAPAnalysisAgent if request.layer == 'master' else GAPAnalysisAgent
    
    # Initialize Agent with context AND user_role
    agent = AgentClass(
        project_id=request.project_id, 
        layer=request.layer, 
        script_content=request.script_content,
        query_result=request.query_result,
        language=request.language,
        user_role=current_user.role
    )
    
    # Run Agent
    try:
        # Log User Input IF auto_save
        if request.auto_save:
            log_interaction(request.project_id, current_user.user_id, "CHAT_INPUT", {"message": request.message}, request.layer, request.script_content)
        
        response = agent.run(request.message, request.history)
        
        # Log Agent Output IF auto_save
        if request.auto_save:
            log_interaction(request.project_id, current_user.user_id, "CHAT_OUTPUT", {"reply": response}, request.layer, request.script_content)
        
        return {"reply": response}
    except Exception as e:
        return {"reply": f"Agent Error: {str(e)}"}

import json

@router.post("/api/projects/{project_id}/confirm_upload_multipart")
async def confirm_upload_multipart(
    project_id: str, 
    file: UploadFile = File(...),
    table_name: str = Form(...),
    schema: str = Form(...),
    current_user: User = Depends(get_current_user)
):
    try:
        schema_list = json.loads(schema)
    except Exception as e:
         raise HTTPException(status_code=400, detail=f"Invalid schema JSON: {str(e)}")
         
    return await IngestionService.handle_csv_ingest(project_id, file, table_name, schema_list)

class SnapshotRequest(BaseModel):
    layer: str
    messages: List[dict]
    script_content: str

@router.post("/api/projects/{project_id}/snapshot")
def save_manual_snapshot(project_id: str, req: SnapshotRequest, current_user: User = Depends(get_current_user)):
    # Log the full state as a snapshot
    # We can store the messages as "content" to restore from.
    # However, existing structure uses action_type CHAT_INPUT/OUTPUT. 
    # For a snapshot, we might want a special type or just log the last state?
    # User said: "save interaction... all message currently displayed... current UI script"
    # To restore correctly using our "Time Travel" logic (which processes event stream), 
    # we might need to log this as a "MANUAL_SNAPSHOT" event containing the full messages list.
    
    log_interaction(
        project_id, 
        current_user.user_id, 
        "MANUAL_SNAPSHOT", 
        {"messages": req.messages}, 
        req.layer, 
        req.script_content
    )
    return {"status": "saved"}
@router.post("/api/projects/{project_id}/upload_parquet")
async def upload_parquet_preview(project_id: str, file: UploadFile = File(...), current_user: User = Depends(get_current_user)):
    return await IngestionService.handle_parquet_preview(file)

@router.post("/api/projects/{project_id}/confirm_upload_parquet")
async def confirm_upload_parquet(
    project_id: str, 
    file: UploadFile = File(...),
    table_name: str = Form(...),
    schema: str = Form(...),
    current_user: User = Depends(get_current_user)
):
    try:
        schema_list = json.loads(schema)
    except Exception as e:
         raise HTTPException(status_code=400, detail=f"Invalid schema JSON: {str(e)}")
         
    return await IngestionService.handle_parquet_ingest(project_id, file, table_name, schema_list)

class AssetPreviewRequest(BaseModel):
    table_id: str

@router.post("/api/projects/{project_id}/assets/preview")
def preview_asset(project_id: str, request: AssetPreviewRequest, current_user: User = Depends(get_current_user)):
    return IngestionService.get_table_preview(project_id, request.table_id)



import re

def _register_script_tables(project_id: str, script_content: str):
    """
    Parses SQL script for ALL table/view creation targets and registers them.
    Handles: "CREATE TABLE `p.d.t`", "CREATE VIEW `p.d.t`", etc.
    """
    if not script_content:
        return

    # Regex to find `project.dataset.table` pattern after CREATE ...
    # We look for 3 parts separated by dots, optionally quoted
    pattern = r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?\s*`?([a-zA-Z0-9_\-]+)\.([a-zA-Z0-9_\-]+)\.([a-zA-Z0-9_\-]+)`?"
    
    matches = re.findall(pattern, script_content, re.IGNORECASE)
    
    rows = []
    ts = datetime.utcnow().isoformat()
    
    for match in matches:
        # match = (project, dataset, table)
        # Verify project matches current project (optional safety, but Master Agent might cross projects?)
        # For now assume mostly correct.
        
        full_uri = f"{match[0]}.{match[1]}.{match[2]}"
        resource_id = match[2]
        dataset_id = match[1]
        
        # Infer layer from dataset: v3_proj_{pid}_{layer}
        # If dataset doesn't match convention, default to 'gda' or similar?
        layer = "gda" # Default
        if "_source" in dataset_id: layer = "source"
        elif "_mda" in dataset_id: layer = "mda"
        elif "_gda" in dataset_id: layer = "gda"
        elif "_cda" in dataset_id: layer = "cda"
        
        rows.append({
            "resource_id": resource_id,
            "project_id": project_id,
            "layer": layer,
            "type": "TABLE",
            "bq_uri": full_uri,
            "created_at": ts,
            "transformation_script": script_content
        })

    if not rows:
        return
        
    # Upsert Logic
    # We delete existing entry for this table and re-insert to update script
    # Or use MERGE. Let's use Delete + Insert for simplicity in Python loop or Batch.
    # Actually, let's use the MERGE query pattern we had, but for each row.
    # To be efficient, let's just use Delete-Insert for the batch.
    
    try:
        # 1. Delete old metadata for these resources
        r_ids = [f"'{r['resource_id']}'" for r in rows]
        if r_ids:
            q_del = f"""
                DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
                WHERE project_id = '{project_id}' AND resource_id IN ({",".join(r_ids)})
            """
            bq_client.client.query(q_del).result()
            
        # 2. Insert new
        bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources", rows)
        print(f"Registered {len(rows)} tables from script.")
    except Exception as e:
        print(f"Failed to register script tables: {e}")



@router.post("/api/projects/{project_id}/run_script")
async def run_script(
    project_id: str, 
    request: RunScriptRequest,
    current_user: User = Depends(get_current_user)
):
    """
    Executes a SQL script with Role-Based Permissions.
    - Data Analyst: SELECT ONLY.
    - Data Engineer/Product Owner: Full Access.
    """
    # ENFORCE ROLE PERMISSIONS
    if current_user.role == ROLE_DATA_ANALYST:
        # Simple heuristic check for forbidden keywords in DDL/DML
        forbidden = ["CREATE", "DROP", "INSERT", "UPDATE", "DELETE", "MERGE", "ALTER", "TRUNCATE"]
        upper_script = request.script.upper()
        if any(keyword in upper_script for keyword in forbidden):
             raise HTTPException(status_code=403, detail="Data Analysts are restricted to SELECT queries only.")

    try:
        # Job Config with safety limits for SELECT
        # We rely on manual iteration limit for response payload size safety
        job_config = bigquery.QueryJobConfig()
        
        job = bq_client.client.query(request.script, job_config=job_config)
        
        # Wait for result
        try:
             rows_iter = job.result() 
        except Exception as e:
             raise HTTPException(status_code=400, detail=f"Query Execution Failed: {str(e)}")

        # We manually limit to 1000 for the response payload
        max_rows = 1000
        count = 0
        result_rows = []
        is_select = False
        
        # Iterating rows will reveal if it's a SELECT or compatible return type
        try:
            for row in rows_iter:
                # If we get here, it has rows
                is_select = True
                if count < max_rows:
                    # Convert to dict
                    row_dict = dict(row)
                    # Serialize values
                    for k, v in row_dict.items():
                        if isinstance(v, (datetime, date)):
                            row_dict[k] = v.isoformat()
                    result_rows.append(row_dict)
                count += 1
                # If we hit limit + 1, we know it's truncated
                if count > max_rows:
                    break
        except Exception:
            # Not a SELECT or no rows returned
            pass

        # MULTI-TABLE REGISTRATION LOGIC
        # Instead of checking job.destination (which creates 1 entry),
        # we parse the script for ALL created tables.
        _register_script_tables(project_id, request.script)

        return {
            "status": "success", 
            "is_select": is_select,
            "rows": result_rows, 
            "total_rows_scanned": count, 
            "truncated": count > max_rows,
            "job_id": job.job_id
        }
    except Exception as e:
        print(f"Error in run_script: {e}")
        raise HTTPException(status_code=500, detail=f"Script execution failed: {str(e)}")
    finally:
        # Log Execution Attempt (Success or Fail) - Capturing variables for logic
        # If job passed, it's successful execution
        log_interaction(project_id, current_user.user_id, "EXECUTE_SCRIPT", {"script": request.script}, request.layer, request.script)



class SaveScriptRequest(BaseModel):
    script_name: str
    script_content: str
    language: str 
    layer: str

@router.post("/api/projects/{project_id}/scripts")
def save_script(
    project_id: str,
    request: SaveScriptRequest,
    current_user: User = Depends(get_current_user)
):
    if current_user.role == ROLE_DATA_ANALYST:
        raise HTTPException(status_code=403, detail="Analysts cannot save transformation scripts.")

    if not bq_client.client:
        raise HTTPException(status_code=500, detail="BigQuery client not initialized")

    resource_id = request.script_name
    script_type = f"SCRIPT_{request.language.upper()}" 
    
    q_delete = f"""
        DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
        WHERE project_id = @pid AND resource_id = @rid AND layer = @layer
    """
    del_conf = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("pid", "STRING", project_id),
            bigquery.ScalarQueryParameter("rid", "STRING", resource_id),
            bigquery.ScalarQueryParameter("layer", "STRING", request.layer)
        ]
    )
    bq_client.client.query(q_delete, job_config=del_conf).result()

    rows = [{
        "resource_id": resource_id,
        "project_id": project_id,
        "layer": request.layer,
        "type": script_type,
        "bq_uri": "stored_procedure", # Placeholder
        "created_at": datetime.utcnow().isoformat(),
        "transformation_script": request.script_content
    }]
    
    bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources", rows)
    return {"status": "success", "resource_id": resource_id}

# --- APPROVAL WORKFLOW ROUTES ---

class ApprovalRequestSchema(BaseModel):
    request_id: str
    project_id: str
    requester_user_id: str
    requester_email: Optional[str] = None
    script_content: str
    status: str # PENDING, APPROVED, REJECTED
    created_at: datetime
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_comment: Optional[str] = None

class ApprovalSubmission(BaseModel):
    script_content: str
    layer: str = "mda"

class ReviewAction(BaseModel):
    action: str # APPROVE, REJECT
    comment: Optional[str] = None

@router.post("/api/projects/{project_id}/approval-requests")
def submit_approval_request(project_id: str, sub: ApprovalSubmission, current_user: User = Depends(get_current_user)):
    # 1. Role Check: Only Data Engineer can submit (Technically anyone except READ-ONLY, but mostly DE)
    if current_user.role == ROLE_DATA_ANALYST:
        raise HTTPException(status_code=403, detail="Analysts cannot submit DDL requests.")

    if not bq_client.client:
        raise HTTPException(status_code=500, detail="BigQuery client not initialized")

    req_id = str(uuid.uuid4())
    created_at = datetime.utcnow()
    
    q_insert = f"""
        INSERT INTO `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests`
        (request_id, project_id, requester_user_id, script_content, status, created_at, reviewed_by, reviewed_at, review_comment)
        VALUES
        (@rid, @pid, @uid, @script, 'PENDING', @time, NULL, NULL, NULL)
    """
    # 3. Insert
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("rid", "STRING", req_id),
            bigquery.ScalarQueryParameter("pid", "STRING", project_id),
            bigquery.ScalarQueryParameter("uid", "STRING", current_user.user_id),
            bigquery.ScalarQueryParameter("script", "STRING", sub.script_content),
            bigquery.ScalarQueryParameter("time", "TIMESTAMP", created_at),
        ]
    )
    bq_client.client.query(q_insert, job_config=job_config).result()
    
    log_interaction(project_id, current_user.user_id, "SUBMIT_APPROVAL", {"request_id": req_id}, sub.layer, sub.script_content)

    return {"status": "success", "request_id": req_id}

@router.get("/api/projects/{project_id}/approval-requests", response_model=List[ApprovalRequestSchema])
def list_approval_requests(project_id: str, status: Optional[str] = None, current_user: User = Depends(get_current_user)):
    # PO sees all. DE sees theirs? Or all? Let's say all for now within project.
    
    query = f"""
        SELECT 
            ar.request_id, ar.project_id, ar.requester_user_id, u.email as requester_email,
            ar.script_content, ar.status, ar.created_at, 
            ar.reviewed_by, ar.reviewed_at, ar.review_comment
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests` ar
        LEFT JOIN `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` u
          ON ar.requester_user_id = u.user_id
        WHERE ar.project_id = @pid
    """
    params = [bigquery.ScalarQueryParameter("pid", "STRING", project_id)]
    
    if status:
        query += " AND ar.status = @status"
        params.append(bigquery.ScalarQueryParameter("status", "STRING", status))
        
    query += " ORDER BY ar.created_at DESC"
    
    job_config = bigquery.QueryJobConfig(query_parameters=params)
    results = []
    for row in bq_client.client.query(query, job_config=job_config):
        r = dict(row)
        # Serialize datetime
        if isinstance(r['created_at'], (datetime, date)): r['created_at'] = r['created_at'].isoformat()
        if isinstance(r['reviewed_at'], (datetime, date)): r['reviewed_at'] = r['reviewed_at'].isoformat()
        
        results.append(ApprovalRequestSchema(**r))
        
    return results

@router.post("/api/projects/{project_id}/approval-requests/{request_id}/review")
def review_approval_request(
    project_id: str, 
    request_id: str, 
    action: ReviewAction, 
    current_user: User = Depends(get_current_user)
):
    # Only Product Owner can review
    if current_user.role != ROLE_PRODUCT_OWNER:
        raise HTTPException(status_code=403, detail="Only Product Owner can review requests.")
        
    # 1. Fetch Request
    q_fetch = f"""
        SELECT script_content, status 
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests` 
        WHERE request_id = @rid
    """
    conf = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("rid", "STRING", request_id)])
    res = list(bq_client.client.query(q_fetch, job_config=conf).result())
    if not res:
        raise HTTPException(status_code=404, detail="Request not found")
        
    req_row = res[0]
    if req_row['status'] != 'PENDING':
        raise HTTPException(status_code=400, detail="Request is not PENDING")
        
    new_status = "APPROVED" if action.action == "APPROVE" else "REJECTED"
    reviewed_at = datetime.utcnow().isoformat()
    
    # 2. Update Status
    q_update = f"""
        UPDATE `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests`
        SET status = @status, reviewed_by = @reviewer, reviewed_at = @time, review_comment = @comment
        WHERE request_id = @rid
    """
    upd_conf = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("status", "STRING", new_status),
            bigquery.ScalarQueryParameter("reviewer", "STRING", current_user.email),
            bigquery.ScalarQueryParameter("time", "TIMESTAMP", reviewed_at),
            bigquery.ScalarQueryParameter("comment", "STRING", action.comment or ""),
            bigquery.ScalarQueryParameter("rid", "STRING", request_id)
        ]
    )
    bq_client.client.query(q_update, job_config=upd_conf).result()
    
    return {"status": "success", "action": action.action}

@router.post("/api/projects/{project_id}/approval-requests/{request_id}/execute")
def execute_approval_request(
    project_id: str, 
    request_id: str, 
    current_user: User = Depends(get_current_user)
):
    # Only Data Engineer can execute
    if current_user.role != ROLE_DATA_ENGINEER:
        raise HTTPException(status_code=403, detail="Only Data Engineers can execute approved requests.")
        
    # 1. Fetch Request
    q_fetch = f"""
        SELECT script_content, status 
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests` 
        WHERE request_id = @rid
    """
    conf = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("rid", "STRING", request_id)])
    res = list(bq_client.client.query(q_fetch, job_config=conf).result())
    if not res:
        raise HTTPException(status_code=404, detail="Request not found")
        
    req_row = res[0]
    if req_row['status'] != 'APPROVED':
        raise HTTPException(status_code=400, detail="Request must be APPROVED before execution.")

    # 2. Execute Script
    try:
        job = bq_client.client.query(req_row['script_content'])
        job.result() # Wait for completion
        
        # Register Resource if DDL
        if job.destination:
            dest_table_id = str(job.destination)
            parts = dest_table_id.split('.')
            if len(parts) >= 2:
                r_id = parts[-1]
                d_id = parts[-2]
                layer_inferred = d_id.split('_')[-1]
                
                rows = [{
                    "resource_id": r_id, "project_id": project_id, "layer": layer_inferred,
                    "type": "TABLE", "bq_uri": dest_table_id, "created_at": datetime.utcnow().isoformat(),
                    "transformation_script": req_row['script_content']
                }]
                try:
                    bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources", rows)
                except:
                    pass

        # 3. Update Status to EXECUTED
        q_update = f"""
            UPDATE `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests`
            SET status = 'EXECUTED'
            WHERE request_id = @rid
        """
        conf_upd = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("rid", "STRING", request_id)])
        bq_client.client.query(q_update, job_config=conf_upd).result()
        
        return {"status": "success", "message": "Script executed successfully."}
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Execution Failed: {str(e)}")



@router.get("/api/projects/{project_id}/dashboard-stats")
def get_dashboard_stats(project_id: str, current_user: User = Depends(get_current_user)):
    # Count assets per layer
    q = f"""
        SELECT layer, COUNT(*) as count
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
        WHERE project_id = @pid
        GROUP BY layer
    """
    conf = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("pid", "STRING", project_id)])
    counts = {row['layer']: row['count'] for row in bq_client.client.query(q, job_config=conf)}
    
    return {
        "source": counts.get('source', 0),
        "raw": counts.get('raw', 0),
        "mda": counts.get('mda', 0),
        "gda": counts.get('gda', 0),
        "cda": counts.get('cda', 0)
    }


def check_admin(user: User):
    # Enforce Product Owner only
    if user.role != ROLE_PRODUCT_OWNER:
        raise HTTPException(status_code=403, detail=f"Admin access required (Rule: {ROLE_PRODUCT_OWNER})")
        

@router.get("/api/me")
def get_current_user_info(current_user: User = Depends(get_current_user)):
    return {
        "user_id": current_user.user_id,
        "email": current_user.email,
        "role": current_user.role
    }

@router.get("/api/admin/check")
def check_is_admin(current_user: User = Depends(get_current_user)):
    return {"is_admin": current_user.role == ROLE_PRODUCT_OWNER}

@router.get("/api/admin/users")
def get_all_users(current_user: User = Depends(get_current_user)):
    check_admin(current_user)
    
    query = f"""
        SELECT user_id, email, role, created_at
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users`
        ORDER BY created_at DESC
    """
    query_job = bq_client.client.query(query)
    results = [dict(row) for row in query_job]
    # Serialize datetime
    for r in results:
        if isinstance(r['created_at'], (datetime, date)):
             r['created_at'] = r['created_at'].isoformat()
    return results

class AdminCreateUser(BaseModel):
    email: str
    password: str
    role: str = "user"

@router.post("/api/admin/users")
def create_user_admin(user_in: AdminCreateUser, current_user: User = Depends(get_current_user)):
    check_admin(current_user)
    
    # Check if exists
    check = f"""SELECT 1 FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` WHERE email = @email"""
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("email", "STRING", user_in.email)]
    )
    if list(bq_client.client.query(check, job_config=job_config).result()):
         raise HTTPException(status_code=400, detail="Email already registered")

    user_id = str(uuid.uuid4())
    hashed_pwd = get_password_hash(user_in.password)
    created_at = datetime.utcnow().isoformat()
    
    rows = [{
        "user_id": user_id,
        "email": user_in.email,
        "hashed_password": hashed_pwd,
        "role": user_in.role,
        "created_at": created_at
    }]
    
    errors = bq_client.client.insert_rows_json(f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users", rows)
    if errors:
         raise HTTPException(status_code=500, detail=str(errors))
         
    return {"status": "success", "user_id": user_id}

@router.delete("/api/admin/users/{user_id}")
def delete_user_admin(user_id: str, current_user: User = Depends(get_current_user)):
    check_admin(current_user)
    if user_id == current_user.user_id:
        raise HTTPException(status_code=400, detail="Cannot delete your own admin account")
        
    query = f"""DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users` WHERE user_id = @id"""
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", user_id)]
    )
    bq_client.client.query(query, job_config=job_config).result()
    return {"status": "deleted"}

class AdminResetPassword(BaseModel):
    new_password: str

@router.put("/api/admin/users/{user_id}/password")
def reset_user_password(user_id: str, pwd: AdminResetPassword, current_user: User = Depends(get_current_user)):
    check_admin(current_user)
    hashed = get_password_hash(pwd.new_password)
    
    query = f"""
        UPDATE `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users`
        SET hashed_password = @pwd
        WHERE user_id = @id
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("pwd", "STRING", hashed),
            bigquery.ScalarQueryParameter("id", "STRING", user_id),
        ]
    )
    bq_client.client.query(query, job_config=job_config).result()
    return {"status": "updated"}

@router.get("/api/admin/projects")
def get_all_projects_admin(current_user: User = Depends(get_current_user)):
    check_admin(current_user)
    
    query = f"""
        SELECT project_id, owner_user_id, name, created_at
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects`
        ORDER BY created_at DESC
    """
    results = [dict(row) for row in bq_client.client.query(query)]
    for r in results:
        if isinstance(r['created_at'], (datetime, date)):
             r['created_at'] = r['created_at'].isoformat()
    return results

@router.delete("/api/admin/projects/{project_id}")
def delete_project_admin(project_id: str, current_user: User = Depends(get_current_user)):
    check_admin(current_user)
    if not bq_client.client:
         raise HTTPException(status_code=500, detail="BigQuery client not initialized")
    
    # 1. Cleanup Related Tables
    # Resources
    q_del_resources = f"""
        DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
        WHERE project_id = @id
    """
    # Access
    q_del_access = f"""
        DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.project_access`
        WHERE project_id = @id
    """
    # Approval Requests
    q_del_approvals = f"""
        DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.approval_requests`
        WHERE project_id = @id
    """
    
    # Execute Cleanups with separate configs
    try:
        # 1. Resources
        conf_res = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", project_id)]
        )
        bq_client.client.query(q_del_resources, job_config=conf_res).result()
    except Exception as e:
        print(f"Warning: Failed to cleanup resources: {e}")

    try:
        # 2. Access
        conf_acc = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", project_id)]
        )
        bq_client.client.query(q_del_access, job_config=conf_acc).result()
    except Exception as e:
        print(f"Warning: Failed to cleanup access: {e}")

    try:
        # 3. Approvals
        conf_app = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", project_id)]
        )
        bq_client.client.query(q_del_approvals, job_config=conf_app).result()
    except Exception as e:
        print(f"Warning: Failed to cleanup approvals: {e}")
    except Exception as e:
        print(f"Warning: Partial cleanup failure: {e}")

    # 2. Delete Project Record
    query = f"""
        DELETE FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.projects`
        WHERE project_id = @id
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", project_id)]
    )
    bq_client.client.query(query, job_config=job_config).result()
    
    # 2. Delete Datasets
    # Reconstruct safe id logic
    safe_project_id = project_id.replace("-", "_") # Project ID is likely already safe name, but apply same logic
    
    for layer in ["source", "raw", "mda", "gda", "cda"]:
        dataset_id = f"{bq_client.client.project}.v3_proj_{safe_project_id}_{layer}"
        try:
            bq_client.client.delete_dataset(dataset_id, delete_contents=True, not_found_ok=True)
        except Exception as e:
            print(f"Failed to delete dataset {dataset_id}: {e}")
            
    return {"status": "deleted"}


# --- Ingestion: External BigQuery ---

@router.post("/api/projects/{project_id}/ingest/bq/list-datasets")
async def list_external_bq_datasets(
    project_id: str,
    key_file: UploadFile = File(...),
    current_user: User = Depends(get_current_user)
):
    contents = await key_file.read()
    try:
        key_info = json.loads(contents)
    except Exception as e:
        raise HTTPException(status_code=400, detail="Invalid JSON key file")
    
    datasets = IngestionService.list_external_datasets(key_info)
    return {"datasets": datasets}

@router.post("/api/projects/{project_id}/ingest/bq/list-tables")
async def list_external_bq_tables(
    project_id: str,
    dataset_id: str = Form(...),
    key_file: UploadFile = File(...),
    current_user: User = Depends(get_current_user)
):
    contents = await key_file.read()
    try:
        key_info = json.loads(contents)
    except Exception as e:
        raise HTTPException(status_code=400, detail="Invalid JSON key file")
        
    tables = IngestionService.list_external_tables(key_info, dataset_id)
    return {"tables": tables}

@router.post("/api/projects/{project_id}/ingest/bq/import")
async def import_external_bq_table(
    project_id: str,
    source_dataset: str = Form(...),
    source_table: str = Form(...),
    target_table_name: str = Form(...),
    key_file: UploadFile = File(...),
    current_user: User = Depends(get_current_user)
):
    contents = await key_file.read()
    try:
        key_info = json.loads(contents)
    except Exception as e:
        raise HTTPException(status_code=400, detail="Invalid JSON key file")

    return IngestionService.import_external_table(
        project_id, 
        key_info, 
        source_dataset, 
        source_table, 
        target_table_name
    )

@router.post("/api/projects/{project_id}/sync_assets")
def sync_project_assets(project_id: str, current_user: User = Depends(get_current_user)):
    if not bq_client.client:
        raise HTTPException(status_code=500, detail="BigQuery client not initialized")
        
    discovered_count = 0
    layers = ["source", "raw", "mda", "gda", "cda"]
    safe_pid = project_id.replace("-", "_")
    
    # 1. Get Registered Assets
    q_reg = f"""
        SELECT resource_id, layer 
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources`
        WHERE project_id = @pid
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("pid", "STRING", project_id)]
    )
    registered = set()
    for row in bq_client.client.query(q_reg, job_config=job_config):
        registered.add((row['resource_id'], row['layer']))
        
    new_assets = []
    
    for layer in layers:
        dataset_id = f"v3_proj_{safe_pid}_{layer}"
        dataset_ref = f"{bq_client.client.project}.{dataset_id}"
        
        try:
            tables = list(bq_client.client.list_tables(dataset_ref))
            for table in tables:
                if (table.table_id, layer) not in registered:
                    # Discovered new asset!
                    # Generate DDL
                    # We can fetch table schema to build a CREATE TABLE statement
                    t_ref = bq_client.client.get_table(table)
                    
                    schema_str = ", ".join([f"{f.name} {f.field_type}" for f in t_ref.schema])
                    ddl = f"CREATE TABLE `{dataset_ref}.{table.table_id}` ({schema_str})"
                    
                    new_assets.append({
                        "resource_id": table.table_id,
                        "project_id": project_id,
                        "layer": layer,
                        "type": "TABLE",
                        "bq_uri": f"{dataset_ref}.{table.table_id}",
                        "created_at": datetime.utcnow().isoformat(),
                        "transformation_script": ddl # Auto-generated DDL
                    })
                    discovered_count += 1
        except Exception as e:
            print(f"Skipping sync for {dataset_id}: {e}")
            
    # Batch Insert New Assets
    if new_assets:
        try:
            table_ref = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.resources"
            bq_client.client.insert_rows_json(table_ref, new_assets)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to register discovered assets: {e}")
            
    return {"status": "success", "discovered": discovered_count, "details": new_assets}
class VisualiseRequest(BaseModel):
    message: str

from agent import VisualizationAgent
import json

@router.post("/api/projects/{project_id}/visualise")
def visualise(project_id: str, request: VisualiseRequest, current_user: User = Depends(get_current_user)):
    # Initialize Viz Agent
    print(f"DEBUG: Initializing VisualizationAgent for project {project_id}")
    try:
        agent = VisualizationAgent(
            project_id=project_id,
            layer='master', 
            user_role=current_user.role
        )
        print("DEBUG: Agent initialized. Running...")
        
        response_str = agent.run(request.message)
        print(f"DEBUG: Agent raw response: {response_str[:200]}...") # Print first 200 chars
        
        # Agent prompt instructs to return pure JSON.
        # But LLM might add markdown. Clean it.
        cleaned = response_str.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned.replace("```json", "").replace("```", "")
        if cleaned.startswith("```"):
             cleaned = cleaned.replace("```", "")
             
        try:
            response_json = json.loads(cleaned)
            print("DEBUG: JSON parsed successfully.")
            return response_json
        except json.JSONDecodeError as e:
            print(f"DEBUG: JSON Parse Error: {e}")
            # Fallback if LLM failed JSON
            return {
                "sql": "",
                "chartType": "error",
                "explanation": f"Failed to parse Agent response: {response_str}",
                "data": []
            }
            
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"CRITICAL ERROR in visualise: {e}")
@router.post("/api/admin/reset-demo")
def trigger_demo_reset(current_user: User = Depends(get_current_user)):
    # Basic Authorization: Only Product Owner or special Admin
    if current_user.role != ROLE_PRODUCT_OWNER:
         raise HTTPException(status_code=403, detail="Only Product Owners can reset the demo environment.")
    
    try:
        # Lazy import to avoid circular dependency
        from reset_platform_for_demo import reset_demo_env
        reset_demo_env()
        return {"status": "success", "message": "Demo environment has been reset."}
    except Exception as e:
        print(f"Reset Error: {e}")
        raise HTTPException(status_code=500, detail=f"Reset Failed: {str(e)}")

@router.get("/api/projects/{project_id}/history")
def get_project_history_route(project_id: str, layer: Optional[str] = None, current_user: User = Depends(get_current_user)):
    # Use SQLite implementation
    # If layer is None, maybe we want all? database.py get_project_history requires layer.
    # Let's verify database.py.
    # Line 69: WHERE project_id = ? AND layer = ?
    # If layer is missing, we might want to return empty or all.
    # For now, let's assume layer is passed or return all if I modify database.py.
    # But usually frontend passes it.
    
    if layer:
        return get_project_history(project_id, layer)
    else:
        # Fallback: Get all interactions for project (if supported) or just empty list to avoid error
        # Re-implementing "get all" for SQLite here if needed, or modify database.py.
        # Let's modify database.py to make layer optional?
        # Or just loop valid layers? Easier to modify database.py.
        # For now, let's just assume layer is passed from Chatbot and Admin.
        # If Admin passes "master", "gda", etc.
        # User reported "no master layer" earlier. 
        
        # Actually, let's look at database.py again.
        return get_project_history(project_id, layer if layer else "master") # Default to master?

@router.get("/api/projects/{project_id}/latest-state")
def get_latest_state(project_id: str, current_user: User = Depends(get_current_user)):
    ensure_interactions_table()
    
    query = f"""
        SELECT screen_state
        FROM `{bq_client.client.project}.{bq_client.ADMIN_DATASET}.interactions`
        WHERE project_id = @pid AND screen_state != "" AND screen_state IS NOT NULL
        ORDER BY timestamp DESC
        LIMIT 1
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("pid", "STRING", project_id)]
    )
    res = list(bq_client.client.query(query, job_config=job_config))
    if res:
        return {"screen_state": res[0]["screen_state"]}
    return {"screen_state": ""}


# --- Admin Interaction Management ---

class InteractionUpdate(BaseModel):
    content: dict
    screen_state: str

@router.delete("/api/admin/interactions/{interaction_id}")
def admin_delete_interaction(interaction_id: str, current_user: User = Depends(get_current_user)):
    # In a real app, verify admin role here: if current_user.role != 'Product Owner': raise ...
    delete_interaction(interaction_id)
    return {"status": "success"}

@router.put("/api/admin/interactions/{interaction_id}")
def admin_update_interaction(interaction_id: str, update: InteractionUpdate, current_user: User = Depends(get_current_user)):
    # Verify admin role
    update_interaction(interaction_id, update.content, update.screen_state)
    return {"status": "success"}

# --- Prompt Library Routes ---

class PromptItem(BaseModel):
    prompt_text: str
    sql_script: str
    ai_response: str

@router.get("/api/projects/{project_id}/prompts")
def get_prompts(project_id: str, current_user: User = Depends(get_current_user)):
    # Optional: Check access permissions here if needed
    prompts = get_project_prompts(project_id)
    return prompts

@router.post("/api/projects/{project_id}/prompts")
def create_prompt(project_id: str, item: PromptItem, current_user: User = Depends(get_current_user)):
    # Check Admin/Owner access logic if strictly required, simplified for now
    pid = add_prompt_to_library(project_id, item.prompt_text, item.sql_script, item.ai_response)
    if pid:
        return {"status": "success", "id": pid}
    raise HTTPException(status_code=500, detail="Failed to add prompt")

@router.delete("/api/prompts/{prompt_id}")
def delete_prompt_route(prompt_id: str, current_user: User = Depends(get_current_user)):
    delete_prompt(prompt_id)
    return {"status": "success"}
