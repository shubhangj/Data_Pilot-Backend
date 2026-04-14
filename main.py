from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from datetime import timedelta
from routes import router
from auth import Token, create_access_token, get_current_user, User, ACCESS_TOKEN_EXPIRE_MINUTES, get_user_by_email, verify_password
from bigquery_client import bq_client

from dotenv import load_dotenv

load_dotenv()

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://code-kpmg.web.app",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://localhost:5174",
        "https://gap-analysis-464608.web.app",
        "https://atlasflow-sdlc.firebaseapp.com"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

@app.post("/token", response_model=Token)
async def login_for_access_token(form_data: OAuth2PasswordRequestForm = Depends()):
    # OAuth2PasswordRequestForm has username field, which we treat as email
    user = get_user_by_email(form_data.username) 
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.email}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}

@app.get("/users/me/", response_model=User)
async def read_users_me(current_user: User = Depends(get_current_user)):
    return current_user

@app.get("/bq/test")
def test_bq_connection(current_user: User = Depends(get_current_user)):
    """
    Test the BigQuery connection.
    """
    if not bq_client.client:
        return {"status": "error", "message": "BigQuery client not initialized"}
    
    try:
        # Simple query to test connection
        query_job = bq_client.query("SELECT 1")
        result = query_job.result()
        return {"status": "ok", "message": "Connected to BigQuery", "project": bq_client.client.project}
    except Exception as e:
        return {"status": "error", "message": str(e)}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
