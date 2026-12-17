"""YouTube metadata extraction using yt-dlp"""

from typing import Dict, Optional

from common.youtube_urls import is_channel_id
from common.ytdlp_session import youtube_session


def get_playlist_metadata(playlist_id: str) -> Optional[Dict]:
    """
    Fetch playlist metadata from YouTube
    
    Args:
        playlist_id: YouTube playlist ID
        
    Returns:
        Dictionary with playlist metadata or None if failed
    """
    url = f"https://www.youtube.com/playlist?list={playlist_id}"
    
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'playlist_items': '1',  # Only fetch first item to get playlist info
    }
    
    try:
        with youtube_session(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            
            if not info:
                return None
            
            # Extract thumbnail (try multiple qualities)
            thumbnail = None
            if info.get('thumbnails'):
                # Get highest quality thumbnail
                thumbnail = info['thumbnails'][-1].get('url')
            
            return {
                'title': info.get('title', f'Playlist {playlist_id[:8]}'),
                'description': info.get('description', ''),
                'channel_name': info.get('uploader', info.get('channel', '')),
                'channel_id': info.get('uploader_id', info.get('channel_id', '')),
                'thumbnail_url': thumbnail or '',
                'item_count': info.get('playlist_count', 0),
            }
    except Exception as e:
        print(f"Failed to fetch playlist metadata for {playlist_id}: {e}")
        return None


def get_channel_metadata(channel_id: str) -> Optional[Dict]:
    """
    Fetch channel metadata from YouTube
    
    Args:
        channel_id: Parsed YouTube channel ID, handle or legacy c/ or user/ path
        
    Returns:
        Dictionary with channel metadata or None if failed
    """
    by_id = is_channel_id(channel_id)
    if by_id:
        url = f"https://www.youtube.com/channel/{channel_id}"
    elif channel_id.startswith(('@', 'c/', 'user/')):
        url = f"https://www.youtube.com/{channel_id}"
    else:
        url = f"https://www.youtube.com/@{channel_id}"
    
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'playlist_items': '0',  # Don't extract videos
    }
    
    try:
        with youtube_session(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            
            if not info:
                return None
            
            # An alias is never a fallback ID. A direct ID must resolve to itself.
            actual_channel_id = info.get('channel_id', channel_id if by_id else None)
            if not is_channel_id(actual_channel_id) or (by_id and actual_channel_id != channel_id):
                return None
            
            # Extract thumbnails
            thumbnail = None
            if info.get('thumbnails'):
                thumbnail = info['thumbnails'][-1].get('url')
            
            return {
                'channel_id': actual_channel_id,
                'channel_name': info.get('channel', info.get('uploader', f'Channel {channel_id[:8]}')),
                'channel_description': info.get('description', ''),
                'channel_thumbnail': thumbnail or '',
                # A flat channel lookup can include explicit nulls for unknown counts.
                'subscriber_count': info.get('channel_follower_count') or 0,
                'video_count': info.get('playlist_count') or 0,
            }
    except Exception as e:
        print(f"Failed to fetch channel metadata for {channel_id}: {e}")
        return None
