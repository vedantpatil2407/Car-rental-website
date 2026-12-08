import hashlib
import logging
import os
import time
import urllib.parse
import uuid
import requests
from PIL import Image, UnidentifiedImageError
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)


class CarImageStorageService:
    """
    Validates uploaded vehicle images and persists them either to Cloudinary
    (when credentials are configured) or to local persistent Django media storage.
    """

    ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
    ALLOWED_PIL_FORMATS = {'JPEG', 'PNG', 'WEBP'}
    ALLOWED_CONTENT_TYPES = {'image/jpeg', 'image/jpg', 'image/png', 'image/webp'}

    @classmethod
    def validate_uploaded_image(cls, uploaded_file):
        """Validate extension, MIME type, file size, and actual image binary contents."""
        if not uploaded_file:
            return

        max_bytes = getattr(settings, 'MAX_CAR_IMAGE_SIZE_BYTES', 5 * 1024 * 1024)
        if uploaded_file.size > max_bytes:
            max_mb = max_bytes // (1024 * 1024)
            raise ValidationError(
                f"Image file is too large ({uploaded_file.size / (1024 * 1024):.1f} MB). Maximum allowed size is {max_mb} MB."
            )

        _, ext = os.path.splitext(uploaded_file.name or '')
        ext = ext.lower()
        if ext not in cls.ALLOWED_EXTENSIONS:
            raise ValidationError(
                "Unsupported file extension. Please upload a JPG, JPEG, PNG, or WEBP image."
            )

        content_type = (getattr(uploaded_file, 'content_type', '') or '').lower()
        if content_type and content_type not in cls.ALLOWED_CONTENT_TYPES:
            raise ValidationError(
                f"Unsupported image MIME type ({content_type}). Only JPEG, PNG, and WEBP images are allowed."
            )

        try:
            uploaded_file.seek(0)
            with Image.open(uploaded_file) as img:
                img.verify()
                img_format = (img.format or '').upper()
            if img_format not in cls.ALLOWED_PIL_FORMATS:
                raise ValidationError(
                    "Invalid image format detected. Please upload a valid JPG, PNG, or WEBP photo."
                )
        except ValidationError:
            raise
        except (UnidentifiedImageError, OSError, Exception):
            raise ValidationError(
                "The uploaded file appears to be corrupted or is not a valid image."
            )
        finally:
            try:
                uploaded_file.seek(0)
            except Exception:
                pass

    @classmethod
    def _cloudinary_signature(cls, params, api_secret):
        sorted_pairs = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
        payload = f"{sorted_pairs}{api_secret}".encode("utf-8")
        return hashlib.sha1(payload).hexdigest()

    @classmethod
    def upload_to_cloudinary(cls, uploaded_file, folder="keys_to_your_freedom/cars"):
        """Upload a validated image file to Cloudinary via signed REST API."""
        cloud_name = getattr(settings, "CLOUDINARY_CLOUD_NAME", "")
        api_key = getattr(settings, "CLOUDINARY_API_KEY", "")
        api_secret = getattr(settings, "CLOUDINARY_API_SECRET", "")

        if not (cloud_name and api_key and api_secret):
            raise RuntimeError("Cloudinary credentials are not configured.")

        timestamp = int(time.time())
        sign_params = {
            "folder": folder,
            "timestamp": timestamp,
        }
        signature = cls._cloudinary_signature(sign_params, api_secret)

        upload_url = f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload"
        uploaded_file.seek(0)
        response = requests.post(
            upload_url,
            data={
                "api_key": api_key,
                "timestamp": timestamp,
                "folder": folder,
                "signature": signature,
            },
            files={"file": (uploaded_file.name, uploaded_file.read(), getattr(uploaded_file, "content_type", "image/jpeg"))},
            timeout=20,
        )
        if response.status_code != 200:
            raise RuntimeError(f"Cloudinary upload failed ({response.status_code}): {response.text[:200]}")

        data = response.json()
        secure_url = data.get("secure_url")
        if not secure_url:
            raise RuntimeError("Cloudinary response did not include a secure image URL.")
        return {
            "url": secure_url,
            "public_id": data.get("public_id", ""),
        }

    @classmethod
    def delete_from_cloudinary(cls, public_id):
        """Best-effort cleanup of a replaced Cloudinary image."""
        if not public_id or not getattr(settings, "CLOUDINARY_ENABLED", False):
            return
        try:
            cloud_name = settings.CLOUDINARY_CLOUD_NAME
            api_key = settings.CLOUDINARY_API_KEY
            api_secret = settings.CLOUDINARY_API_SECRET
            timestamp = int(time.time())
            signature = cls._cloudinary_signature({"public_id": public_id, "timestamp": timestamp}, api_secret)
            requests.post(
                f"https://api.cloudinary.com/v1_1/{cloud_name}/image/destroy",
                data={
                    "public_id": public_id,
                    "api_key": api_key,
                    "timestamp": timestamp,
                    "signature": signature,
                },
                timeout=10,
            )
        except Exception as exc:
            logger.warning("Failed to clean up Cloudinary asset %s: %s", public_id, exc)

    @classmethod
    def delete_local_image(cls, image_field):
        """Best-effort deletion of a local media file when replaced or cleared."""
        if not image_field:
            return
        try:
            storage = image_field.storage
            name = image_field.name
            if name and storage.exists(name):
                storage.delete(name)
        except Exception as exc:
            logger.warning("Failed to remove old local car image %s: %s", getattr(image_field, "name", ""), exc)

    @classmethod
    def apply_car_image(cls, car, uploaded_file=None, provided_url="", original_image_url="", remove_uploaded_image=False):
        """
        Persist uploaded image (to Cloudinary if configured, else local MEDIA_ROOT)
        or preserve/update image_url cleanly.
        """
        provided_url = (provided_url or "").strip()

        if uploaded_file:
            cls.validate_uploaded_image(uploaded_file)
            old_public_id = car.image_public_id

            if getattr(settings, "CLOUDINARY_ENABLED", False):
                result = cls.upload_to_cloudinary(uploaded_file)
                if car.image:
                    cls.delete_local_image(car.image)
                    car.image = None
                if old_public_id and old_public_id != result["public_id"]:
                    cls.delete_from_cloudinary(old_public_id)
                car.image_url = result["url"]
                car.image_public_id = result["public_id"]
            else:
                # Generate collision-free filename in media/cars/
                _, ext = os.path.splitext(uploaded_file.name or "")
                safe_name = f"car_{uuid.uuid4().hex[:12]}{ext.lower() or '.jpg'}"
                if car.image:
                    cls.delete_local_image(car.image)
                if old_public_id:
                    cls.delete_from_cloudinary(old_public_id)
                    car.image_public_id = ""
                car.image.save(safe_name, uploaded_file, save=False)
                # Clear stale external URL so local upload is unambiguously active
                car.image_url = ""
            return

        if remove_uploaded_image and car.image:
            cls.delete_local_image(car.image)
            car.image = None

        if provided_url and provided_url != (original_image_url or "").strip():
            # Owner explicitly entered a new URL; clear previous local file if any
            if car.image:
                cls.delete_local_image(car.image)
                car.image = None
            car.image_url = provided_url
        elif not car.image and not car.image_url and provided_url:
            car.image_url = provided_url

    @classmethod
    def save_gallery_image(cls, gallery_item, uploaded_file):
        """Validate and persist a CarImage file to Cloudinary or local media storage."""
        cls.validate_uploaded_image(uploaded_file)
        old_public_id = gallery_item.image_public_id

        if getattr(settings, "CLOUDINARY_ENABLED", False):
            result = cls.upload_to_cloudinary(uploaded_file, folder="keys_to_your_freedom/cars/gallery")
            if gallery_item.image:
                cls.delete_local_image(gallery_item.image)
                gallery_item.image = None
            if old_public_id and old_public_id != result["public_id"]:
                cls.delete_from_cloudinary(old_public_id)
            gallery_item.image_url = result["url"]
            gallery_item.image_public_id = result["public_id"]
        else:
            _, ext = os.path.splitext(uploaded_file.name or "")
            safe_name = f"gallery_{uuid.uuid4().hex[:12]}{ext.lower() or '.jpg'}"
            if gallery_item.image:
                cls.delete_local_image(gallery_item.image)
            if old_public_id:
                cls.delete_from_cloudinary(old_public_id)
                gallery_item.image_public_id = ""
            gallery_item.image.save(safe_name, uploaded_file, save=False)
            gallery_item.image_url = ""

        gallery_item.save()

    @classmethod
    def delete_gallery_image(cls, gallery_item):
        """Remove gallery photo record along with its local or Cloudinary asset."""
        if gallery_item.image:
            cls.delete_local_image(gallery_item.image)
        if gallery_item.image_public_id:
            cls.delete_from_cloudinary(gallery_item.image_public_id)
        gallery_item.delete()

    @classmethod
    def process_car_gallery_updates(cls, car, post_data, files_data):
        """
        Handle deletion, replacement, caption updates, and multi-file additions
        for a car's gallery photos (up to CarImage.MAX_GALLERY_PHOTOS = 5).
        Returns a summary dict {'added': int, 'replaced': int, 'deleted': int, 'errors': list[str], 'warnings': list[str]}.
        """
        from .models import CarImage

        summary = {'added': 0, 'replaced': 0, 'deleted': 0, 'errors': [], 'warnings': []}

        # 1. Delete marked gallery photos
        delete_ids = []
        for raw_id in post_data.getlist('delete_gallery_ids'):
            try:
                delete_ids.append(int(raw_id))
            except (TypeError, ValueError):
                continue

        if delete_ids:
            to_delete = list(car.gallery_images.filter(id__in=delete_ids))
            for item in to_delete:
                cls.delete_gallery_image(item)
                summary['deleted'] += 1

        # 2. Update captions and/or replace existing gallery photos
        existing_items = list(car.gallery_images.all())
        for item in existing_items:
            caption_key = f"gallery_caption_{item.id}"
            if caption_key in post_data:
                new_caption = (post_data.get(caption_key) or "").strip()[:120]
                if new_caption != item.caption:
                    item.caption = new_caption
                    item.save(update_fields=['caption'])

            replace_file = files_data.get(f"replace_gallery_file_{item.id}")
            if replace_file:
                try:
                    cls.save_gallery_image(item, replace_file)
                    summary['replaced'] += 1
                except ValidationError as exc:
                    summary['errors'].append(f"Photo #{item.id} ({replace_file.name}): {', '.join(exc.messages)}")
                except Exception as exc:
                    summary['errors'].append(f"Photo #{item.id} upload failed: {exc}")

        # 3. Add new gallery photos (up to MAX_GALLERY_PHOTOS)
        new_files = files_data.getlist('gallery_images')
        if new_files:
            current_count = car.gallery_images.count()
            available_slots = max(0, CarImage.MAX_GALLERY_PHOTOS - current_count)

            if available_slots == 0:
                summary['warnings'].append(
                    f"Gallery already has {CarImage.MAX_GALLERY_PHOTOS} photos. Delete or replace an existing photo to add more."
                )
            else:
                if len(new_files) > available_slots:
                    summary['warnings'].append(
                        f"Only {available_slots} additional photo slot(s) available (max {CarImage.MAX_GALLERY_PHOTOS} gallery photos). Extra files were skipped."
                    )
                    new_files = new_files[:available_slots]

                new_captions = post_data.getlist('new_gallery_captions')
                next_order = (car.gallery_images.order_by('-display_order').values_list('display_order', flat=True).first() or 0) + 1
                for idx, uploaded in enumerate(new_files):
                    try:
                        cls.validate_uploaded_image(uploaded)
                        cap = (new_captions[idx] if idx < len(new_captions) else '').strip()[:120]
                        new_item = CarImage(car=car, caption=cap, display_order=next_order + idx)
                        cls.save_gallery_image(new_item, uploaded)
                        summary['added'] += 1
                    except ValidationError as exc:
                        summary['errors'].append(f"{uploaded.name}: {', '.join(exc.messages)}")
                    except Exception as exc:
                        summary['errors'].append(f"{uploaded.name} upload failed: {exc}")

        return summary


class NotificationService:
    """
    Automated notification engine for Keys to your freedom car rentals.
    Handles multi-channel notifications (Email & WhatsApp) with clear offline payment notices.
    """

    @staticmethod
    def get_business_contact():
        return {
            'name': 'Keys to your freedom',
            'phone': '+91 98765 43210',
            'whatsapp': '+919876543210',
            'email': 'rentals@keystoyourfreedom.com',
            'payment_instructions': 'Payment is due offline upon physical vehicle inspection (Cash or UPI). No online advance payment required.'
        }

    @classmethod
    def generate_whatsapp_text(cls, booking, event_type='REQUEST_SUBMITTED'):
        """
        Generate rich WhatsApp formatted text for instant customer notifications and owner follow-up.
        """
        biz = cls.get_business_contact()
        
        if event_type == 'CONFIRMED':
            text = (
                f"🎉 *BOOKING CONFIRMED — {biz['name']}*\n\n"
                f"Dear {booking.customer_name},\n"
                f"Your vehicle booking is *CONFIRMED*!\n\n"
                f"📋 *Booking Ref:* `{booking.booking_ref}`\n"
                f"🚗 *Vehicle:* {booking.car.brand} {booking.car.model} ({booking.car.vehicle_class})\n"
                f"📅 *Pickup:* {booking.pickup_date} at {booking.pickup_time}\n"
                f"📍 *Pickup Point:* {booking.pickup_location.name if booking.pickup_location else 'Main Terminal'}\n"
                f"📅 *Return:* {booking.return_date} at {booking.return_time}\n"
                f"🛣️ *Included KM:* {booking.total_free_km} KM\n\n"
                f"💰 *Offline Payment Summary:*\n"
                f"• Rental Fee ({booking.total_days} days): ₹{booking.net_rental_amount:,}\n"
                f"• Refundable Security Deposit: ₹{booking.security_deposit:,}\n"
                f"• *Total Due at Pickup:* ₹{booking.payable_at_pickup:,}\n\n"
                f"ℹ️ *Payment Method:* Pay upon pickup via *UPI or Cash* after verifying the car.\n"
                f"📄 Please carry your original Driving License and Aadhaar/Govt ID.\n\n"
                f"📞 Helpdesk: {biz['phone']}\n"
                f"Enjoy your drive with {biz['name']}!"
            )
        elif event_type == 'REJECTED':
            text = (
                f"⚠️ *BOOKING UPDATE — {biz['name']}*\n\n"
                f"Dear {booking.customer_name},\n"
                f"We regret to inform you that vehicle *{booking.car.brand} {booking.car.model}* is currently unavailable for your selected dates ({booking.pickup_date} to {booking.return_date}).\n\n"
                f"Ref: `{booking.booking_ref}`\n"
                f"Please reply or contact us at {biz['phone']} to view alternative available vehicles."
            )
        elif event_type == 'CANCELLED':
            text = (
                f"ℹ️ *BOOKING CANCELLED — {biz['name']}*\n\n"
                f"Dear {booking.customer_name},\n"
                f"Your booking reference `{booking.booking_ref}` has been successfully cancelled.\n"
                f"No cancellation fees apply for offline reservations. We hope to serve you again soon!"
            )
        else: # REQUEST_SUBMITTED (default)
            text = (
                f"🚗 *BOOKING REQUEST RECEIVED — {biz['name']}*\n\n"
                f"Dear {booking.customer_name},\n"
                f"Thank you for requesting a self-drive rental with *{biz['name']}*!\n\n"
                f"📋 *Ref ID:* `{booking.booking_ref}`\n"
                f"🚘 *Car:* {booking.car.brand} {booking.car.model}\n"
                f"📅 *Dates:* {booking.pickup_date} ({booking.pickup_time}) to {booking.return_date} ({booking.return_time})\n"
                f"📍 *Pickup Location:* {booking.pickup_location.name if booking.pickup_location else 'Main Terminal'}\n"
                f"💵 *Payable on Pickup (UPI/Cash):* ₹{booking.payable_at_pickup:,}\n\n"
                f"⏳ *Status:* Pending confirmation. Our fleet manager will verify and confirm within 15 minutes."
            )
        return text

    @classmethod
    def get_whatsapp_deep_link(cls, booking, event_type='REQUEST_SUBMITTED'):
        """Create clickable wa.me direct link with pre-encoded message text."""
        raw_phone = str(booking.customer_whatsapp or booking.customer_mobile)
        phone = ''.join(filter(str.isdigit, raw_phone))
        message = cls.generate_whatsapp_text(booking, event_type)
        encoded_message = urllib.parse.quote(message)
        return f"https://wa.me/{phone}?text={encoded_message}"

    @classmethod
    def send_automated_notifications(cls, booking, event_type='REQUEST_SUBMITTED', request=None):
        """
        Trigger both email dispatch and WhatsApp automation recording.
        """
        results = {'email_sent': False, 'whatsapp_link': cls.get_whatsapp_deep_link(booking, event_type)}

        # 1. Email Notification Dispatch
        if booking.customer_email:
            try:
                subject_map = {
                    'REQUEST_SUBMITTED': f"Booking Request Received — {booking.booking_ref} | Keys to your freedom",
                    'CONFIRMED': f"🎉 Booking Confirmed! Ref: {booking.booking_ref} | Keys to your freedom",
                    'REJECTED': f"Booking Update: {booking.booking_ref} | Keys to your freedom",
                    'CANCELLED': f"Booking Cancelled: {booking.booking_ref} | Keys to your freedom",
                }
                subject = subject_map.get(event_type, f"Booking Update — {booking.booking_ref}")
                
                plain_body = cls.generate_whatsapp_text(booking, event_type)
                
                from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'rentals@keystoyourfreedom.com')
                send_mail(
                    subject=subject,
                    message=plain_body,
                    from_email=from_email,
                    recipient_list=[booking.customer_email],
                    fail_silently=True
                )
                booking.email_status = 'SENT'
                booking.save(update_fields=['email_status'])
                results['email_sent'] = True
            except Exception as e:
                logger.error(f"Failed to send email to {booking.customer_email}: {e}")
                booking.email_status = 'FAILED'
                booking.save(update_fields=['email_status'])

        return results
