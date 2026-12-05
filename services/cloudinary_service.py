import cloudinary
import cloudinary.uploader
import cloudinary.api

from core.config import Config


def _ensure_configured():
    if Config.CLOUDINARY_CLOUD_NAME and Config.CLOUDINARY_API_KEY and Config.CLOUDINARY_API_SECRET:
        cloudinary.config(
            cloud_name=Config.CLOUDINARY_CLOUD_NAME,
            api_key=Config.CLOUDINARY_API_KEY,
            api_secret=Config.CLOUDINARY_API_SECRET,
            secure=True,
        )
        return True
    return False


_ensure_configured()


def upload_image(file, folder="swimtrackpro/general"):
    """
    Upload an image file to Cloudinary.
    Returns the secure URL of the uploaded image or None if failed.
    """
    try:
        if not file or not _ensure_configured():
            return None
        response = cloudinary.uploader.upload(file, folder=folder)
        return response.get('secure_url')
    except Exception as e:
        print(f"Cloudinary upload error: {e}")
        return None


def delete_image(url):
    """
    Delete an image from Cloudinary using its URL.
    """
    try:
        if not url or not _ensure_configured():
            return False

        parts = url.split('/')
        if 'upload' in parts:
            upload_idx = parts.index('upload')
            public_id_with_ext = "/".join(parts[upload_idx+2:])
            public_id = public_id_with_ext.rsplit('.', 1)[0]

            response = cloudinary.uploader.destroy(public_id)
            return response.get('result') == 'ok'
    except Exception as e:
        print(f"Cloudinary delete error: {e}")
    return False


def get_images_in_folder(folder="swimtrackpro/general", max_results=50):
    """
    Fetch all images in a specific Cloudinary folder.
    """
    try:
        if not _ensure_configured():
            return []
        response = cloudinary.api.resources(type="upload", prefix=folder, max_results=max_results)
        return [res.get('secure_url') for res in response.get('resources', []) if res.get('secure_url')]
    except Exception as e:
        print(f"Cloudinary fetch error: {e}")
        return []
