#
# Copyright (c) 2024–2025, LiveKit (adapted from Daily)
#
# SPDX-License-Identifier: BSD 2-Clause License
#

"""LiveKit + Twilio SIP dial-out voice bot implementation."""

import asyncio
import os
from typing import Any, Optional
from livekit import api
from livekit.protocol.sip import TransferSIPParticipantRequest
from livekit.protocol.sip import CreateSIPParticipantRequest, SIPParticipantInfo
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException  # Added for custom server
from loguru import logger
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.runner.types import RunnerArguments
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.livekit.transport import LiveKitParams, LiveKitTransport
from pipecat.frames.frames import LLMMessagesAppendFrame,TTSSpeakFrame
from server_utils import AgentRequest, DialoutSettings
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams

load_dotenv(override=True)


call_transfer_function = FunctionSchema(
    name="call_transfer_function",
    description="Function the bot can call to transfer to an operator",
    properties={
        "caller_name": {
            "type": "string",
            "description": "Name of the Caller",
        },
    },
    required=["caller_name"]
)

class DialoutManager:
    """Manages dialout attempts with retry logic.

    Handles the complexity of initiating outbound calls with automatic retry
    on failure, up to a configurable maximum number of attempts.

    Args:
        api: LiveKitAPI instance
        sip_trunk_id: ID of the SIP outbound trunk
        to_number: E.164 phone number to dial
        room_name: LiveKit room name
        from_number: Optional requested from_number (for logging)
        max_retries: Maximum number of dialout attempts (default: 5)
    """

    def __init__(
        self,
        api: api.LiveKitAPI,
        sip_trunk_id: str,
        to_number: str,
        room_name: str,
        from_number: Optional[str] = None,
        max_retries: Optional[int] = 5,
    ):
        self._api = api
        self._sip_trunk_id = sip_trunk_id
        self._to_number = to_number
        self._room_name = room_name
        self._from_number = from_number
        self._max_retries = max_retries
        self._attempt_count = 0
        self._is_successful = False
        self._participant: Optional[SIPParticipantInfo] = None

    async def attempt_dialout(self) -> bool:
        """Attempt to start a dialout call.

        Initiates a SIP participant if retry limit hasn't been reached and
        no successful connection has been made yet.

        Returns:
            True if dialout attempt was initiated, False if max retries reached
            or call already successful
        """
        if self._attempt_count >= self._max_retries:
            logger.error(
                f"Maximum retry attempts ({self._max_retries}) reached. Giving up on dialout to {self._to_number}."
            )
            return False

        if self._is_successful:
            logger.debug("Dialout already successful, skipping attempt")
            return False

        self._attempt_count += 1
        log_msg = f"Attempting dialout (attempt {self._attempt_count}/{self._max_retries}) to: {self._to_number}"
        if self._from_number:
            log_msg += f" (requested from: {self._from_number}; trunk auto-selects)"
        logger.info(log_msg)

        try:
            request = CreateSIPParticipantRequest(
                sip_trunk_id=self._sip_trunk_id,
                sip_call_to=self._to_number,
                room_name=self._room_name,
                participant_identity="sip-caller",
                participant_name="Phone Caller",
                wait_until_answered=False,  # Wait for answer to avoid early media/ringback
                play_dialtone=False,  # Silent while ringing
            )
            self._participant = await self._api.sip.create_sip_participant(request)
            logger.info(f"SIP participant created: {self._participant.participant_id}")
            return True
        except Exception as e:
            logger.error(f"Dialout attempt {self._attempt_count} failed: {e}")
            # Optional: Immediate retry on transient errors (e.g., SIP 4xx)
            if self._attempt_count < self._max_retries:
                await asyncio.sleep(2)  # Backoff
                return await self.attempt_dialout()  # Recursive for simplicity (low depth)
            return False

    def mark_successful(self):
        """Mark the dialout as successful to prevent further retry attempts."""
        self._is_successful = True

    def should_retry(self) -> bool:
        """Check if another dialout attempt should be made.

        Returns:
            True if retry limit not reached and call not yet successful
        """
        return self._attempt_count < self._max_retries and not self._is_successful


async def run_bot(
    transport: LiveKitTransport, 
    dialout_settings: Optional[DialoutSettings], 
    handle_sigint: bool, 
    room_name: str,
    is_sip: bool = False
) -> None:
    """Run the voice bot with the given parameters.

    Args:
        transport: The LiveKit transport instance
        dialout_settings: Optional settings for dialout (None for WebRTC/Inbound)
        handle_sigint: Whether to handle SIGINT
        room_name: LiveKit room name
        is_sip: Whether this is a SIP call (requires 8kHz)
    """
    if dialout_settings:
        logger.info(f"Starting dial-out bot, dialing out to: {dialout_settings.to_number}")
        to_number = dialout_settings.to_number
        from_number = dialout_settings.from_number
    elif is_sip:
        logger.info("Starting inbound SIP bot")
        to_number = None
        from_number = None
    else:
        logger.info("Starting WebRTC bot (no dial-out)")
        to_number = None
        from_number = None

    # LiveKit API for SIP
    livekit_url = os.getenv("LIVEKIT_URL")
    livekit_host = os.getenv("LIVEKIT_HOST") or (livekit_url.replace("wss://", "https://") if livekit_url else None)
    
    livekit_api = api.LiveKitAPI(
        api_key=os.getenv("LIVEKIT_API_KEY"),
        api_secret=os.getenv("LIVEKIT_API_SECRET"),
        url=livekit_host,
    )

    sip_trunk_id = None
    if dialout_settings:
        sip_trunk_id = os.getenv("SIP_TRUNK_ID")
        if not sip_trunk_id:
            logger.error("SIP_TRUNK_ID is missing from environment variables. Dial-out will fail.")
            raise ValueError("SIP_TRUNK_ID required")
        
    stt = DeepgramSTTService(api_key=os.getenv("DEEPGRAM_API_KEY"))
    llm = OpenAILLMService(api_key=os.getenv("OPENAI_API_KEY"))
    tts = CartesiaTTSService(
        api_key=os.getenv("CARTESIA_API_KEY"),
        voice_id="e07c00bc-4134-4eae-9ea4-1a55fb45746b",  # British Reading Lady
    )
    # tts = ElevenLabsTTSService(api_key=os.getenv("ELEVENLABS_API_KEY"),voice_id='1qEiC6qsybMkmnNdVMbK')
    
    async def dial_operator(params: FunctionCallParams):
        content = "I'm transferring you to a supervisor now. Please hold while I connect you."
        message = {"role": "system", "content": content}
        transfer_number = os.getenv("CALL_TRANSFER_NUMBER") 
        transfer_to = f"tel:{transfer_number}"
        await params.llm.push_frame(LLMMessagesAppendFrame([message], run_llm=True))
        print("Caller :",params.arguments["caller_name"])
        transfer_request = TransferSIPParticipantRequest(
            participant_identity="sip-caller",
            room_name=room_name,
            transfer_to=transfer_to,
            play_dialtone=False
        )
        logger.debug(f"Transfer request: {transfer_request}")
        # Transfer caller
        await livekit_api.sip.transfer_sip_participant(transfer_request)
        print("SIP participant transferred successfully")

    llm.register_function(
    "call_transfer_function",
    dial_operator,
    cancel_on_interruption=True,  # Cancel if user interrupts (default: True)
)
    # Create system message and initialize messages list
    messages = [
        {
            "role": "system",
            "content": (
                "You are a friendly phone assistant. Your responses will be read aloud, "
                "so keep them concise and conversational. Avoid special characters or "
                "formatting. Begin by greeting the caller and asking how you can help them today."
            ),
        },
    ]
    tools = ToolsSchema(standard_tools=[call_transfer_function])
    context = LLMContext(messages,tools=tools)
    context_aggregator = LLMContextAggregatorPair(context)

    # Build pipeline
    pipeline = Pipeline(
        [
            transport.input(),  # Transport user input
            stt,
            context_aggregator.user(),  # User responses
            llm,  # LLM
            tts,  # TTS
            transport.output(),  # Transport bot output
            context_aggregator.assistant(),  # Assistant spoken responses
        ]
    )

    # Create pipeline task
    pipeline_params = PipelineParams(
        enable_metrics=True,
        enable_usage_metrics=True,
    )
    
    if is_sip:
        pipeline_params.audio_in_sample_rate = 8000
        pipeline_params.audio_out_sample_rate = 8000


    task = PipelineTask(
        pipeline,
        params=pipeline_params,
    )

    # Initialize dialout manager if settings provided
    dialout_manager = None
    if dialout_settings:
        dialout_manager = DialoutManager(
            livekit_api, sip_trunk_id, to_number, room_name, from_number
        )
    
    @transport.event_handler("on_connected")
    async def on_connected(transport):
        logger.info("Bot joined room")
        if dialout_manager:
            logger.info("Starting dialout")
            await dialout_manager.attempt_dialout()
        else:
            logger.info("Waiting for WebRTC participant")

    @transport.event_handler("on_audio_track_subscribed")
    async def on_audio_track_subscribed(transport, participant_id):
        # We receive the participant SID
        logger.info(f"Audio track subscribed for participant: {participant_id}")       
        if dialout_manager:
            if dialout_manager._participant and participant_id == dialout_manager._participant.participant_id:
                logger.info("SIP caller audio subscribed (answered)")
                dialout_manager.mark_successful()
            

    @transport.event_handler("on_participant_disconnected")
    async def on_participant_disconnected(transport, participant_id):
        logger.info(f"Participant disconnected: {participant_id}")
        
        if dialout_manager:
            if dialout_manager._participant and participant_id == dialout_manager._participant.participant_id:
                logger.warning("SIP caller disconnected")
                if dialout_manager.should_retry():
                    logger.info("Retrying dialout after disconnect")
                    await dialout_manager.attempt_dialout()
                else:
                    logger.error("No more retries; stopping bot")
                    await task.cancel()
        else:
            # WebRTC flow: stop bot immediately when user leaves
            logger.info("WebRTC participant left; stopping bot")
            await task.cancel()

    @transport.event_handler("on_disconnected")
    async def on_disconnected(transport):
        logger.info("Bot disconnected from room")
        await task.cancel()
    

    runner = PipelineRunner(handle_sigint=handle_sigint)

    try:
        await runner.run(task)
    finally:
        await livekit_api.aclose()


async def bot(runner_args: RunnerArguments):
    """Main bot entry point compatible with Pipecat Cloud."""
    try:
        request = AgentRequest.model_validate(runner_args.body)

        # Configure LiveKit params based on mode
        lk_params = LiveKitParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            # vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.2)),
            # turn_analyzer=LocalSmartTurnAnalyzerV3(),
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.2)),
        )

        if request.is_sip:
            # Enforce 8kHz for SIP/Telephony
            lk_params.audio_in_sample_rate = 8000
            lk_params.audio_out_sample_rate = 8000


        transport = LiveKitTransport(
            url=request.url,
            token=request.token,
            room_name=request.room_name,
            params=lk_params,
        )

        await run_bot(
            transport, request.dialout_settings, runner_args.handle_sigint, request.room_name, is_sip=request.is_sip
        )

    except Exception as e:
        logger.error(f"Error running bot: {e}")
        raise e


# Custom local server to replace Pipecat runner (bypasses -t CLI)
app = FastAPI(title="LiveKit Bot Server")


@app.post("/start")
async def start_bot_endpoint(request: Request):
    """Endpoint to start the bot (called by server.py)."""
    data = await request.json()
    body = data.get("body", {})
    create_daily_room = data.get("createDailyRoom", False)  # Ignored for LiveKit

    if not body:
        raise HTTPException(status_code=400, detail="Missing 'body' in request")

    runner_args = RunnerArguments(
        body=body,
    )

    # Run bot in background task
    task = asyncio.create_task(bot(runner_args))
    logger.info("Bot task started")
    return {"status": "started", "task_id": id(task)}


@app.get("/health")
async def health():
    return {"status": "healthy"}


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("BOT_PORT", "7860"))
    logger.info(f"Starting LiveKit bot server on port {port}")
    uvicorn.run("bot:app", host="0.0.0.0", port=port, reload=True)