from flask import Flask, render_template, request, jsonify
import requests
import re
import time
import logging

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    filename='pinterest_downloader.log',
    filemode='a'
)
logger = logging.getLogger(__name__)

# Pinterest's public widget API. It returns the pin's data as JSON,
# including the downloadable 720p MP4 (v1.pinimg.com ... expMp4 ...
# _720w.mp4). The old approach (fetch the pin page HTML and look for
# v.pinimg.com .mp4 links / og:video) no longer works: Pinterest now
# serves a JS shell with no video URL in the HTML.
PIDGETS_URL = 'https://widgets.pinterest.com/v3/pidgets/pins/info/?pin_ids='

# Rate limiting
RATE_LIMIT = {}
MAX_REQUESTS = 10  # Maximum requests per minute per IP
RATE_LIMIT_WINDOW = 60  # seconds

def is_rate_limited(ip):
    """Check if the IP is rate limited"""
    current_time = time.time()
    if ip in RATE_LIMIT:
        # Clean up old entries
        RATE_LIMIT[ip] = [t for t in RATE_LIMIT[ip] if current_time - t < RATE_LIMIT_WINDOW]

        # Check if rate limited
        if len(RATE_LIMIT[ip]) >= MAX_REQUESTS:
            return True

        # Add new request timestamp
        RATE_LIMIT[ip].append(current_time)
        return False
    else:
        # First request from this IP
        RATE_LIMIT[ip] = [current_time]
        return False

app = Flask(__name__)

@app.route('/')
def index():
    return render_template('index.html')

def resolve_pin_id(url):
    """Return the numeric pin ID for a Pinterest URL.

    Full pinterest.com links carry the ID directly. Short pin.it links
    are resolved by following the redirect to the final URL.
    """
    # Direct ID in the URL
    match = re.search(r'pinterest\.[a-z.]+\/pin\/(\d+)', url, re.IGNORECASE)
    if match:
        return match.group(1)

    # Short link: follow the redirect server-side
    if re.search(r'pin\.it\/', url, re.IGNORECASE):
        try:
            resp = requests.head(
                url, allow_redirects=True, timeout=10,
                headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'}
            )
            match = re.search(r'\/pin\/(\d+)', resp.url)
            if match:
                return match.group(1)
        except Exception as e:
            logger.warning('Failed to resolve short link %s: %s', url, e)

    return None

def find_video(pin):
    """Walk the pin JSON and pick the best downloadable MP4.

    Prefers the 720p file (expMp4 ... _720w.mp4), then any MP4.
    Also collects the video thumbnail and notes HLS-only videos.
    """
    best_mp4 = None
    any_mp4 = None
    best_thumb = None
    hls = None

    def walk(obj):
        nonlocal best_mp4, any_mp4, best_thumb, hls
        if isinstance(obj, str):
            if obj.startswith('http'):
                if '.mp4' in obj:
                    if re.search(r'expMp4|720w|720p', obj, re.IGNORECASE):
                        if not best_mp4:
                            best_mp4 = obj
                    elif not any_mp4:
                        any_mp4 = obj
                elif 'videos/thumbnails' in obj:
                    if not best_thumb:
                        best_thumb = obj
                elif '.m3u8' in obj:
                    if not hls:
                        hls = obj
            return
        if isinstance(obj, list):
            for item in obj:
                walk(item)
            return
        if isinstance(obj, dict):
            for value in obj.values():
                walk(value)

    walk(pin)
    return {'mp4': best_mp4 or any_mp4, 'thumb': best_thumb, 'hls': hls}

@app.route('/download', methods=['POST'])
def download_video():
    try:
        url = request.form.get('url')

        if not url:
            return jsonify({'success': False, 'error': 'Please enter a Pinterest URL'})

        # Clean the URL
        url = url.strip()

        # Add protocol if missing
        if not url.startswith('http'):
            url = 'https://' + url

        # Rate limit check
        client_ip = request.remote_addr
        if is_rate_limited(client_ip):
            return jsonify({'success': False, 'error': 'Too many requests. Please wait a minute and try again.'})

        # Get the pin ID
        pin_id = resolve_pin_id(url)
        if not pin_id:
            return jsonify({'success': False, 'error': 'Could not open this short link. Please open the pin in Pinterest and paste the full pinterest.com link here.'})

        # Fetch the pin data from Pinterest's public widget API
        try:
            resp = requests.get(PIDGETS_URL + pin_id, timeout=10)
        except Exception as e:
            logger.warning('Pidgets request failed for pin %s: %s', pin_id, e)
            return jsonify({'success': False, 'error': 'Could not reach Pinterest. Please try again.'})

        if resp.status_code != 200:
            return jsonify({'success': False, 'error': f'Failed to fetch Pinterest pin (Status code: {resp.status_code})'})

        try:
            data = resp.json()
        except Exception:
            return jsonify({'success': False, 'error': 'Unexpected response from Pinterest. Please try again.'})

        pins = data.get('data') or []
        if not pins:
            return jsonify({'success': False, 'error': 'Pin not found. Please check the link and try again.'})

        found = find_video(pins[0])

        if not found['mp4']:
            if found['hls']:
                return jsonify({'success': False, 'error': 'This video is only available as a stream and cannot be downloaded as a file.'})
            return jsonify({'success': False, 'error': 'No video found on this Pinterest page. Please make sure the URL contains a video.'})

        video_url = found['mp4']
        thumbnail_url = found['thumb']

        # Log success for debugging
        logger.info('Successfully extracted video URL for pin %s: %s', pin_id, video_url)

        return jsonify({
            'success': True,
            'video_url': video_url,
            'thumbnail_url': thumbnail_url,
            'video_info': {
                'size': 'Unknown',
                'type': 'video/mp4'
            }
        })

    except Exception as e:
        logger.exception('Error processing request: %s', e)
        return jsonify({'success': False, 'error': f'Error processing request: {str(e)}'})

if __name__ == '__main__':
    # Run locally on your computer only
    app.run(host='127.0.0.1', port=5000, debug=False)
