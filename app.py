import os
import hashlib
import difflib
import base64
import time
import uuid
from email.message import EmailMessage
from flask import Flask, request, jsonify, redirect, session
from google.cloud import firestore
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from agent import run_batch_triage

os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'
os.environ['OAUTHLIB_RELAX_TOKEN_SCOPE'] = '1'

app = Flask(__name__)
# Static secret key so Cloud Run instances don't lose their memory
app.secret_key = "learner_plus_hackathon_master_key" 
db = firestore.Client()
LEDGER_SHEET_NAME = "Credit Opportunities from Learner+"

# Required Scopes for the SaaS
SCOPES = [
    'https://www.googleapis.com/auth/drive',
    'https://www.googleapis.com/auth/gmail.send',
    'https://www.googleapis.com/auth/userinfo.email'
]

def client_config():
    """Generates the OAuth config dynamically from environment variables."""
    return {
        "web": {
            "client_id": os.environ.get("GOOGLE_CLIENT_ID"),
            "client_secret": os.environ.get("GOOGLE_CLIENT_SECRET"),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [f"{os.environ.get('BASE_URL')}/oauth-callback"]
        }
    }

# ==========================================
# SAAS FRONTEND & ONBOARDING FLOW
# ==========================================

@app.route('/')
def index():
    """The sleek, hackathon-winning landing page."""
    return f'''
    <html style="background-color: #0F172A; color: #F8FAFC; font-family: system-ui, sans-serif; text-align: center; padding-top: 100px;">
        <body>
            <h1 style="font-size: 3rem; margin-bottom: 10px;">Learner+ AI</h1>
            <p style="font-size: 1.2rem; color: #94A3B8; margin-bottom: 40px;">The Invisible Clinical Assistant. Capturing CME credit at the speed of thought.</p>
            <a href="/login" style="background-color: #3B82F6; color: white; padding: 15px 30px; text-decoration: none; border-radius: 8px; font-weight: bold; font-size: 1.1rem; transition: background 0.3s;">
                Connect Workspace
            </a>
        </body>
    </html>
    '''

@app.route('/login')
def login():
    """Step 1: Redirect the user to Google's consent screen."""
    flow = Flow.from_client_config(client_config(), scopes=SCOPES)
    flow.redirect_uri = f"{os.environ.get('BASE_URL')}/oauth-callback"
    
    auth_url, state = flow.authorization_url(prompt='consent', access_type='offline', include_granted_scopes='true')
    session['state'] = state
    
    # Save the secret handshake Google generated for PKCE
    session['code_verifier'] = flow.code_verifier
    
    return redirect(auth_url)

@app.route('/oauth-callback')
def oauth_callback():
    """Step 2: Google sends the user back with an authorization code."""
    flow = Flow.from_client_config(client_config(), scopes=SCOPES, state=session['state'])
    flow.redirect_uri = f"{os.environ.get('BASE_URL')}/oauth-callback"
    
    # Hand the secret handshake to the new flow instance
    flow.code_verifier = session.get('code_verifier')
    
    secure_url = request.url.replace('http://', 'https://')
    flow.fetch_token(authorization_response=secure_url)
    credentials = flow.credentials

    # Build services for this specific user
    drive_service = build('drive', 'v3', credentials=credentials)
    sheets_service = build('sheets', 'v4', credentials=credentials)
    
    user_email = drive_service.about().get(fields="user(emailAddress)").execute()['user']['emailAddress']
    
    # Set up their Master Ledger Sheet
    sheet_id = None
    query = f"name='{LEDGER_SHEET_NAME}' and trashed=false and 'me' in owners"
    items = drive_service.files().list(q=query, spaces='drive').execute().get('files', [])
    if items:
        sheet_id = items[0]['id']
    else:
        file_metadata = {'name': LEDGER_SHEET_NAME, 'mimeType': 'application/vnd.google-apps.spreadsheet'}
        sheet_id = drive_service.files().create(body=file_metadata, fields='id').execute().get('id')
        headers = [['File Name', 'Source Link', 'Topic', 'Context', 'Claim Link']]
        sheets_service.spreadsheets().values().update(spreadsheetId=sheet_id, range='Sheet1!A1:E1', valueInputOption='RAW', body={'values': headers}).execute()

    # Programmatically set up the Webhook Watch!
    channel_id = str(uuid.uuid4())
    start_page_token = drive_service.changes().getStartPageToken().execute().get('startPageToken')
    
    # Calculate 24 hours from right now, in milliseconds
    expiration_time_ms = int(time.time() * 1000) + (24 * 60 * 60 * 1000)

    watch_body = {
        'id': channel_id,
        'type': 'web_hook',
        'address': f"{os.environ.get('BASE_URL')}/workspace-webhook",
        'expiration': str(expiration_time_ms)
    }
    
    watch_response = drive_service.changes().watch(pageToken=start_page_token, body=watch_body).execute()

    # Save everything to our multi-tenant database
    db.collection('users').document(user_email).set({
        'refresh_token': credentials.refresh_token,
        'channel_id': channel_id,
        'sheet_id': sheet_id,
        'resource_id': watch_response.get('resourceId'),
        'onboarded_at': firestore.SERVER_TIMESTAMP
    }, merge=True)

    return f'''
    <html style="background-color: #0F172A; color: #10B981; font-family: system-ui; text-align: center; padding-top: 100px;">
        <h2>Success! Learner+ is now active in your Workspace.</h2>
        <p style="color: #94A3B8;">You can close this window and go write some clinical notes.</p>
    </html>
    '''

# ==========================================
# SAAS MULTI-TENANT WEBHOOK ENGINE
# ==========================================

def send_summary_email(gmail_service, user_email, cme_list, ledger_url):
    message = EmailMessage()
    bullets = "\n".join(cme_list)
    message.set_content(
        f"Your AI Assistant has silently logged new CME Opportunities from your recent workflow:\n\n{bullets}\n\n"
        f"Review your updated Portfolio Sheet here:\n{ledger_url}"
    )
    message['To'] = user_email
    message['From'] = user_email
    message['Subject'] = f"Learner+ Alert: {len(cme_list)} New CME(s) Logged"

    encoded_message = base64.urlsafe_b64encode(message.as_bytes()).decode()
    gmail_service.users().messages().send(userId="me", body={'raw': encoded_message}).execute()

@app.route('/workspace-webhook', methods=['POST'])
def workspace_webhook():
    if request.headers.get('X-Goog-Resource-State') == 'sync':
        return jsonify({"status": "Sync confirmed"}), 200

    # 1. Who is sending this webhook?
    channel_id = request.headers.get('X-Goog-Channel-Id')
    if not channel_id:
        return jsonify({"status": "Missing Channel ID"}), 400

    # 2. Look up the specific doctor in our database
    users_ref = db.collection('users').where('channel_id', '==', channel_id).stream()
    user_doc = next(users_ref, None)
    
    if not user_doc:
        return jsonify({"status": "Unknown user"}), 200
        
    user_data = user_doc.to_dict()
    user_email = user_doc.id
    
    # 3. Rebuild their API credentials dynamically
    creds = Credentials(
        token=None,
        refresh_token=user_data['refresh_token'],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ.get("GOOGLE_CLIENT_ID"),
        client_secret=os.environ.get("GOOGLE_CLIENT_SECRET")
    )

    try:
        drive_service = build('drive', 'v3', credentials=creds)
        sheets_service = build('sheets', 'v4', credentials=creds)
        gmail_service = build('gmail', 'v1', credentials=creds)
        
        query = "('me' in owners) and (mimeType='application/vnd.google-apps.document' or mimeType='application/vnd.google-apps.spreadsheet' or mimeType='application/vnd.google-apps.presentation')"
        items = drive_service.files().list(pageSize=15, orderBy="modifiedTime desc", q=query, fields="files(id, name, mimeType)").execute().get('files', [])
        
        batch_payload = []
        file_metadata_map = {}
        
        for file_info in items:
            file_id, file_name, file_mime = file_info['id'], file_info['name'], file_info['mimeType']
            if file_name == LEDGER_SHEET_NAME: continue
                
            export_mime = 'text/csv' if 'spreadsheet' in file_mime else 'text/plain'
            try:
                content_to_analyze = drive_service.files().export(fileId=file_id, mimeType=export_mime).execute().decode('utf-8')
            except Exception: continue

            if not content_to_analyze.strip(): continue

            current_hash = hashlib.md5(content_to_analyze.encode('utf-8')).hexdigest()
            doc_ref = db.collection('processed_docs').document(file_id)

            @firestore.transactional
            def check_and_claim_file(transaction, ref, hash_val):
                snapshot = ref.get(transaction=transaction)
                logged_topics = snapshot.to_dict().get('logged_topics', []) if snapshot.exists else []
                if snapshot.exists and snapshot.to_dict().get('last_hash') == hash_val:
                    return {'action': 'ignore'}
                transaction.set(ref, {'last_hash': hash_val, 'logged_topics': logged_topics}, merge=True)
                return {'action': 'process', 'topics': logged_topics}

            lock_result = check_and_claim_file(db.transaction(), doc_ref, current_hash)
            if lock_result['action'] == 'ignore': continue

            batch_payload.append({"file_id": file_id, "text": content_to_analyze[:3000]})
            file_metadata_map[file_id] = {"name": file_name, "topics": lock_result['topics'], "doc_ref": doc_ref}

        if not batch_payload:
            return jsonify({"status": "Sweep complete."}), 200

        ai_results = run_batch_triage(batch_payload)
        rows_to_insert = []
        successful_cmes = []
        
        for result in ai_results:
            if not result.is_valid_cme: continue
            meta = file_metadata_map.get(result.file_id)
            if not meta: continue
                
            new_topic = result.clinical_topic.lower().strip()
            logged_topics = meta['topics']
            
            if not any(difflib.SequenceMatcher(None, new_topic, pt).ratio() > 0.55 for pt in logged_topics):
                logged_topics.append(new_topic)
                meta['doc_ref'].set({"logged_topics": logged_topics}, merge=True)
                
                # Create a universal Google Drive link and wrap it in a clean Hyperlink formula
                drive_url = f"https://drive.google.com/file/d/{result.file_id}/view"
                source_link_formula = f'=HYPERLINK("{drive_url}", "Open File")'

                rows_to_insert.append([meta['name'], source_link_formula, result.clinical_topic, result.classification, result.reflection_url])
                successful_cmes.append(f"• {result.clinical_topic} (from {meta['name']})")

        if rows_to_insert:
            sheets_service.spreadsheets().values().append(
                spreadsheetId=user_data['sheet_id'], range='Sheet1!A:E',
                valueInputOption='USER_ENTERED', insertDataOption='INSERT_ROWS',
                body={'values': rows_to_insert}
            ).execute()
            
            ledger_url = f"https://docs.google.com/spreadsheets/d/{user_data['sheet_id']}/edit"
            send_summary_email(gmail_service, user_email, successful_cmes, ledger_url)
            return jsonify({"status": f"Batch success for {user_email}!"}), 200

        return jsonify({"status": "Batch processed. All noise."}), 200

    except Exception as e:
        print(f"CRITICAL ERROR: {str(e)}")
        return jsonify({"status": f"Error: {str(e)}"}), 500

@app.route('/renew-watches', methods=['POST'])
def renew_watches():
    """A cron job hits this route every 12 hours to keep the webhooks alive."""
    if request.args.get('cron_secret') != os.environ.get('CRON_SECRET'):
        return jsonify({"status": "Unauthorized"}), 401

    users_ref = db.collection('users').stream()
    renewed_count = 0
    
    for user_doc in users_ref:
        user_data = user_doc.to_dict()
        user_email = user_doc.id

        try:
            creds = Credentials(
                token=None,
                refresh_token=user_data['refresh_token'],
                token_uri="https://oauth2.googleapis.com/token",
                client_id=os.environ.get("GOOGLE_CLIENT_ID"),
                client_secret=os.environ.get("GOOGLE_CLIENT_SECRET")
            )
            drive_service = build('drive', 'v3', credentials=creds)

            # Try to stop the old expiring channel to be clean
            try:
                if 'resource_id' in user_data:
                    drive_service.channels().stop(body={'id': user_data['channel_id'], 'resourceId': user_data['resource_id']}).execute()
            except Exception:
                pass 

            # Start a brand new, fresh webhook channel
            new_channel_id = str(uuid.uuid4())
            start_page_token = drive_service.changes().getStartPageToken().execute().get('startPageToken')
            expiration_time_ms = int(time.time() * 1000) + (24 * 60 * 60 * 1000)

            watch_body = {
                'id': new_channel_id,
                'type': 'web_hook',
                'address': f"{os.environ.get('BASE_URL')}/workspace-webhook",
                'expiration': str(expiration_time_ms)
            }
            response = drive_service.changes().watch(pageToken=start_page_token, body=watch_body).execute()
            
            # Update the database
            db.collection('users').document(user_email).set({
                'channel_id': new_channel_id,
                'resource_id': response.get('resourceId'),
                'last_renewed': firestore.SERVER_TIMESTAMP
            }, merge=True)
            
            renewed_count += 1
            
        except Exception as e:
            print(f"Failed to renew watch for {user_email}: {e}")

    return jsonify({"status": f"Successfully renewed {renewed_count} active workspaces!"}), 200

if __name__ == "__main__":
    port = int(os.environ.get('PORT', 8080))
    app.run(host='0.0.0.0', port=port)

