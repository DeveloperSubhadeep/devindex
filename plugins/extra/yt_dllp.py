import asyncio
import os
import re
import yt_dlp
import wget # We need wget for the thumbnail download
from pyrogram import Client, filters
from pyrogram.types import Message
from pyrogram.errors import FileIsTooBig
from info import API_ID, API_HASH, BOT_TOKEN, TEMP_DOWNLOAD_DIR, MAX_FILE_SIZE

# --- Initialization ---
app = Client(
    "yt_dlp_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN
)

# Create the download directory if it doesn't exist
if not os.path.isdir(TEMP_DOWNLOAD_DIR):
    os.makedirs(TEMP_DOWNLOAD_DIR)

# --- Core yt-dlp Functions (Synchronous/Blocking) ---

def get_yt_dlp_options(media_type, file_path):
    """
    Returns the yt-dlp configuration dictionary based on media type.
    This function defines the consolidated media handling logic.
    """
    base_options = {
        'format': 'best',
        'outtmpl': os.path.join(TEMP_DOWNLOAD_DIR, '%(id)s.%(ext)s'),
        'cachedir': False,
        'quiet': True,
        'noprogress': True,
        'noplaylist': True,
        'max_filesize': MAX_FILE_SIZE, # Limit to Telegram's general size limit
        'default_search': 'ytsearch1', # Critical for robust search logic
    }

    if media_type == 'audio':
        # Logic: Select best audio, convert to MP3, 320kbps quality
        base_options.update({
            'format': 'bestaudio/best',
            'postprocessors': [
                {'key': 'FFmpegExtractAudio',
                 'preferredcodec': 'mp3',
                 'preferredquality': '320'},
            ],
            'outtmpl': file_path
        })
    elif media_type == 'video':
        # Logic: Select best quality video, convert to MP4
        base_options.update({
            # Best video stream + best audio stream, falling back to overall best mp4
            'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
            'postprocessors': [
                {'key': 'FFmpegVideoConvertor',
                 'preferedformat': 'mp4'},
            ],
            'outtmpl': file_path
        })
        
    return base_options

def search_metadata_sync(query, media_type):
    """
    [BLOCKING] Searches for media using yt-dlp and returns key metadata.
    This runs in a separate thread via asyncio.to_thread.
    """
    try:
        # Use a temporary file path for metadata search just to get info
        temp_path = os.path.join(TEMP_DOWNLOAD_DIR, '%(title)s.%(ext)s')
        ydl_opts = get_yt_dlp_options(media_type, temp_path)
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # We use the raw query here; ytsearch1 handles the search internally
            info = ydl.extract_info(query, download=False)
            
            # Since 'default_search: ytsearch1' is used, info will contain 'entries'
            if info and 'entries' in info:
                info = info['entries'][0]
            
            # Prepare metadata for the main thread
            metadata = {
                'title': info.get('title'),
                'duration': info.get('duration'),
                'uploader': info.get('uploader'),
                'url': info.get('webpage_url'),
                'thumb': info.get('thumbnail'),
                'ext': info.get('ext')
            }
            return metadata
            
    except Exception as e:
        # Log the error but return None to be handled gracefully in the async wrapper
        print(f"Error during metadata search: {e}")
        return None

def download_media_sync(query, media_type, file_name_template):
    """
    [BLOCKING] Downloads the media using yt-dlp.
    This runs in a separate thread via asyncio.to_thread.
    Returns the path to the downloaded file and the thumbnail URL.
    """
    file_path_template = os.path.join(TEMP_DOWNLOAD_DIR, file_name_template)
    ydl_opts = get_yt_dlp_options(media_type, file_path_template)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            result = ydl.extract_info(query, download=True)
            
            if result and 'entries' in result:
                result = result['entries'][0]
            
            # Extract the unique video ID to correctly construct the final path
            file_id = result.get('id')
            
            if media_type == 'audio':
                # mp3 is the preferred codec for audio
                final_ext = 'mp3'
            elif media_type == 'video':
                # mp4 is the preferred format for video
                final_ext = 'mp4'

            # Construct the expected final file path based on 'outtmpl' and post-processor
            final_file_path = os.path.join(TEMP_DOWNLOAD_DIR, f"{file_id}.{final_ext}")

            if os.path.exists(final_file_path):
                # Return the path to the downloaded media file and the thumbnail URL
                return final_file_path, result.get('thumbnail')
            else:
                raise FileNotFoundError(f"Download succeeded but final file not found at: {final_file_path}")

    except Exception as e:
        print(f"Error during download: {e}")
        # Re-raise the exception to be caught in the async handler
        raise e

def download_thumb_sync(thumb_url, file_path):
    """
    [BLOCKING] Downloads the thumbnail synchronously using wget.
    This function will be run in a separate thread.
    """
    try:
        print(f"Downloading thumbnail to: {file_path} from {thumb_url}")
        wget.download(thumb_url, out=file_path)
        return file_path
    except Exception as e:
        print(f"Thumbnail download failed: {e}")
        return None

# --- Pyrogram Command Handlers (Asynchronous) ---

@app.on_message(filters.command("start"))
async def start_command(client: Client, m: Message):
    """Handles the /start command."""
    await m.reply_text(
        "👋 Welcome to the Async YT-DLP Bot!\n\n"
        "Use /song <query> to download a song (MP3, 320kbps).\n"
        "Use /video <query> to download a video (MP4).\n\n"
        "Example: `/song despacito` or `/video interstellar trailer`"
    )

@app.on_message(filters.command(["song", "video"]))
async def media_downloader(client: Client, m: Message):
    """
    The main handler for /song and /video commands.
    Implements Asynchronous Programming and Concurrency Management.
    """
    media_type = m.command[0] # 'song' or 'video'
    
    if len(m.command) < 2:
        await m.reply_text(f"Please provide a search query after the /{media_type} command.")
        return

    query = " ".join(m.command[1:])
    
    # 1. Preliminary Status Update
    m_status = await m.reply_text(
        f"🔎 Searching for '{query}' as a **{media_type.upper()}**...",
        quote=True
    )

    audio_file = None # Path to the downloaded media
    thumb_file = None # Path to the downloaded thumbnail
    
    try:
        # --- Asynchronous Logic: Fetch Metadata ---
        # Move the blocking yt-dlp search off the main Pyrogram event loop.
        metadata = await asyncio.to_thread(search_metadata_sync, query, media_type)

        if not metadata or not metadata.get('url'):
            await m_status.edit("🚫 𝙴𝚁𝚁𝙾𝚁 🚫: Could not find media for your query.")
            return

        # 2. Update Status and Prepare for Download
        await m_status.edit(
            f"📥 Found: **{metadata['title']}**\n"
            f"👤 Uploader: {metadata['uploader']}\n"
            f"⏳ Downloading as **{media_type.upper()}**... (Max size: {MAX_FILE_SIZE // (1024 * 1024)}MB)"
        )
        
        # --- Asynchronous Logic: Download Media ---
        # Move the blocking yt-dlp download operation into a separate thread.
        file_name_template = f"{metadata['url'].split('=')[-1]}.%(ext)s" 
        audio_file, thumb_url = await asyncio.to_thread(download_media_sync, query, media_type, file_name_template)

        if not audio_file:
            await m_status.edit("🚫 𝙴𝚁𝚁𝙾𝚁 🚫: Download failed. The file path was not returned.")
            return
            
        # 3. Handle Thumbnail Download
        if thumb_url:
            thumb_file_temp_path = os.path.join(TEMP_DOWNLOAD_DIR, f"thumb_{os.path.basename(audio_file)}.jpg")
            
            # CRITICAL FIX: Wrap the blocking wget call in asyncio.to_thread
            thumb_file = await asyncio.to_thread(download_thumb_sync, thumb_url, thumb_file_temp_path)
            
            if not thumb_file or not os.path.exists(thumb_file):
                 thumb_file = None # Ensure it's None if download failed

        # 4. Upload the Media
        await m_status.edit(f"⬆️ Uploading **{metadata['title']}** to Telegram...")

        if media_type == 'audio':
            await client.send_audio(
                chat_id=m.chat.id,
                audio=audio_file,
                caption=f"🎧 **{metadata['title']}** by **{metadata['uploader']}**",
                duration=metadata.get('duration'),
                thumb=thumb_file,
                performer=metadata.get('uploader'),
                title=metadata.get('title'),
                reply_to_message_id=m.id
            )
        else: # video
            await client.send_video(
                chat_id=m.chat.id,
                video=audio_file,
                caption=f"🎬 **{metadata['title']}** by **{metadata['uploader']}**",
                duration=metadata.get('duration'),
                thumb=thumb_file,
                reply_to_message_id=m.id
            )

        await m_status.delete() # Successfully completed
        
    except FileIsTooBig:
        # Handle yt-dlp download limit bypass and Telegram limit enforcement
        await m_status.edit(f"⚠️ File is too large! Maximum file size supported is {MAX_FILE_SIZE // (1024 * 1024)}MB.")
    except Exception as e:
        # Generic error handling
        error_msg = str(e) if not isinstance(e, FileNotFoundError) else "Media could not be downloaded or found."
        await m_status.edit(f"🚫 𝙴𝚁𝚁𝙾𝚁 🚫: An unexpected error occurred.\nDetails: `{error_msg}`")
        print(f"Unhandled Error: {e}")

    finally:
        # --- Error Handling and Resource Management (Cleanup Logic) ---
        
        # 1. Clean up the actual downloaded media file
        if audio_file and os.path.exists(audio_file):
            os.remove(audio_file)
            print(f"Cleaned up media file: {audio_file}")

        # 2. Clean up the thumbnail file
        if thumb_file and os.path.exists(thumb_file):
            os.remove(thumb_file)
            print(f"Cleaned up thumbnail file: {thumb_file}")

# --- Start the Bot ---
print("Starting bot...")
app.run()
