# LiveKit + SIP Dial-out Voice Bot

This project demonstrates how to create a voice bot that uses LiveKit's SIP capabilities to make outbound calls to phone numbers.

## How It Works

1. The server receives a dial-out request with the phone number to call.
2. The server creates a LiveKit room and generates an access token.
3. The server starts the bot process (locally or via Pipecat Cloud based on ENV).
4. The bot joins the LiveKit room.
5. The bot initiates a SIP outbound call to the specified phone number via the configured SIP trunk.
6. When the call is answered, the bot conducts the conversation.
7. The bot automatically retries on failure (up to 5 attempts).
8. The bot can transfer the call to a human supervisor if requested.

## Project Structure

This example is organized to be production-ready and easy to customize:

- **`server.py`** - FastAPI server that handles dial-out requests
  - Receives dial-out requests via `/dialout` endpoint
  - Creates LiveKit rooms and tokens
  - Routes to local or production bot deployment
  - Uses shared HTTP session for optimal performance

- **`server_utils.py`** - Utility functions for LiveKit API interactions
  - Data models for dial-out requests and agent configuration
  - Room creation and token generation logic
  - Bot starting logic (production and local modes)

- **`bot.py`** - The voice bot implementation
  - `DialoutManager` class for retry logic
  - Handles the conversation with the person being called
  - Uses Deepgram (STT), OpenAI (LLM), and Cartesia (TTS)
  - Deployed to Pipecat Cloud in production or run locally for development

## Prerequisites

### LiveKit
- A LiveKit Cloud project or self-hosted instance
- A configured SIP Outbound Trunk in LiveKit
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`
- `SIP_TRUNK_ID`

### AI Services
- Deepgram API key for speech-to-text
- OpenAI API key for the LLM inference
- Cartesia API key for text-to-speech

### System
- Python 3.10+
- `uv` package manager (recommended) or pip
- Docker (for production deployment)

## Setup

1. Create a virtual environment and install dependencies

   ```bash
   uv sync
   ```

2. Set up environment variables

   Copy the example file and fill in your API keys:

   ```bash
   cp .env.example .env
   # Edit .env with your API keys
   ```

## Environment Configuration

The bot supports two deployment modes controlled by the `ENV` variable:

### Local Development (`ENV=local`)
- Uses your local server for handling dial-out requests and starting the bot
- Default configuration for development and testing

### Production (`ENV=production`)
- Bot is deployed to Pipecat Cloud; requires `PIPECAT_API_KEY` and `PIPECAT_AGENT_NAME`
- Set these when deploying to production environments
- Your FastAPI server runs either locally or deployed to your infrastructure

## Run the Bot Locally

You'll need two terminal windows open:

1. **Terminal 1**: Start the webhook server:

   ```bash
   uv run server.py
   ```
   This runs on port 8080 and handles dial-out requests.

2. **Terminal 2**: Start the bot server:

   ```bash
   uv run bot.py
   ```
   This runs on port 7860 and handles the bot logic.

3. **Test the dial-out functionality**

   With both servers running, send a dial-out request:

   ```bash
   curl -X POST "http://localhost:8080/dialout" \
     -H "Content-Type: application/json" \
     -d '{
       "dialout_settings": {
         "to_number": "+1234567890"
       }
     }'
   ```
   Replace `+1234567890` with the phone number you want to call.

   The server will create a room, start the bot, and the bot will dial out via SIP. Answer the call to speak with the bot.

4. **Test WebRTC (No Dial-out)**

   You can also test the bot logic directly in a browser without making a phone call:

   ```bash
   curl -X POST "http://localhost:8080/join" \
     -H "Content-Type: application/json" \
     -d '{
       "room_name": "test-room-1"
     }'
   ```
   This returns a `url` and `user_token`. You can use these credentials to join the room using a LiveKit client or the [LiveKit Connection Tester](https://livekit.io/connection-test).

## Production Deployment

You can deploy your bot to Pipecat Cloud and server to your infrastructure to run this bot in a production environment.

### Deploy your Bot to Pipecat Cloud
Follow the Pipecat Cloud documentation to deploy your agent. You'll primarily deploy your `bot.py` file.

### Deploy the Server
The `server.py` handles dial-out requests and should be deployed separately from your bot:
- **Bot**: Runs on Pipecat Cloud (handles the conversation)
- **Server**: Runs on your infrastructure (receives dial-out requests and starts the bot)

### Environment Variables for Production
Add these to your production environment:
```bash
ENV=production
PIPECAT_API_KEY=your_pipecat_cloud_api_key
PIPECAT_AGENT_NAME=your-agent-name
```
The server automatically detects the environment and routes bot starting requests accordingly.

## Customization

### Adding Custom Data to Dial-out Requests
You can extend the `DialoutRequest` model in `server_utils.py` to pass custom data.

### Call Transfer
The bot includes a tool `call_transfer_function` which can transfer the call to a supervisor. The transfer number is currently hardcoded in `bot.py` (`transfer_to = 'tel:+91...'`). You can update this to be dynamic based on your needs.

## Troubleshooting

### Call is not being initiated
- Check that your server.py is running on port 8080
- Check that your bot.py is running on port 7860
- Verify that `SIP_TRUNK_ID` is set correctly in `.env`
- Verify that the `to_number` is in E.164 format (e.g., `+1234567890`)

### Call connects but no bot is heard
- Ensure your LiveKit API key and Secret are correct
- Verify that the Cartesia/ElevenLabs API key is correct
- Check LiveKit dashboard to see if the SIP participant joined the room

### Bot starts but disconnects immediately
- Check the logs for any error messages
- Ensure your server has stable internet connectivity