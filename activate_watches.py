import os
import pickle
import uuid
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# The new "Ledger" Scopes
SCOPES = [
    'https://www.googleapis.com/auth/drive.readonly',
    'https://www.googleapis.com/auth/drive.file',
    'https://www.googleapis.com/auth/gmail.send'
]

YOUR_CLOUD_RUN_URL = "https://credit-fabric-709613016498.us-central1.run.app" 
WEBHOOK_ROUTE = f"{YOUR_CLOUD_RUN_URL}/workspace-webhook"

def authenticate_user():
    creds = None
    if not creds or not creds.valid:
        print("\n=== GOOGLE OAUTH LOGIN ===")
        flow = InstalledAppFlow.from_client_secrets_file('credentials.json', SCOPES)
        creds = flow.run_local_server(port=8080)
        
        with open('token.pickle', 'wb') as token:
            pickle.dump(creds, token)
            
    print("\nAuth Successful! token.pickle generated.")
    return creds

def activate_drive_watch(creds):
    service = build('drive', 'v3', credentials=creds)
    channel_id = str(uuid.uuid4())
    
    response = service.changes().getStartPageToken().execute()
    start_token = response.get('startPageToken')
    
    body = {
        "id": channel_id,
        "type": "web_hook",
        "address": WEBHOOK_ROUTE
    }
    service.changes().watch(pageToken=start_token, body=body).execute()
    print(f"Drive Watch Activated! Channel ID: {channel_id}")

if __name__ == '__main__':
    credentials = authenticate_user()
    activate_drive_watch(credentials)
    print("\n--- Agent is now monitoring Workspace! ---")