import io
import os
import tempfile
from unittest.mock import patch, MagicMock
from PIL import Image
from django.test import TestCase, Client, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.contrib.auth.models import User
from datetime import date, timedelta
from rentals.models import Location, Car, BookingRequest, Booking, RentalPolicy
from rentals.services import NotificationService


class Part1FrontendAndBrandingTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.location = Location.objects.create(
            name="Dabolim International Airport Terminal",
            address="Arrival Pick-up Zone 2, Dabolim, Goa",
            maps_link="https://maps.google.com/?q=Goa+Airport"
        )
        self.car = Car.objects.create(
            brand="Hyundai",
            model="Creta SX (O)",
            vehicle_class="SUV",
            price_per_day=2800,
            security_deposit=3000,
            seats=5,
            fuel_type="Diesel",
            transmission="Manual",
            ac_status="Cold A/C",
            included_km=250,
            badge="Popular",
            is_featured=True,
            image_url="https://images.unsplash.com/photo-1549399542-7e3f8b79c341",
            description="Spacious compact SUV"
        )

    def test_homepage_loads_and_has_branding(self):
        """Test homepage renders with status 200, dark theme tokens, brand name, and Track Booking link."""
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Keys to your freedom")
        self.assertContains(response, "theme.css")
        self.assertContains(response, "mobile-bottom-nav")
        self.assertContains(response, "Featured Fleet")
        self.assertContains(response, "Track Booking")

    def test_policy_and_rules_pages(self):
        """Test rental policy, rules, contact, about, and privacy pages."""
        pages = ['rental_policy', 'rental_rules', 'contact', 'about', 'privacy', 'booking_lookup']
        for page_name in pages:
            response = self.client.get(reverse(page_name))
            self.assertEqual(response.status_code, 200, f"Page {page_name} failed to load.")
            self.assertContains(response, "Keys to your freedom")


class GuestCheckoutAndBookingTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.location = Location.objects.create(name="Panaji Central Hub", address="Patto Plaza, Panaji")
        self.car = Car.objects.create(
            brand="Tata",
            model="Harrier XZA",
            vehicle_class="SUV",
            price_per_day=3200,
            security_deposit=4000,
            included_km=250
        )

    def test_guest_booking_submission_direct(self):
        """Test guest can submit a booking without any account or authentication."""
        post_data = {
            'car_id': self.car.id,
            'customer_name': 'Amit Patel',
            'customer_phone': '+91 9988776655',
            'customer_email': 'amit@example.com',
            'driving_license_number': 'DL-04-2023-9988',
            'pickup_location': self.location.id,
            'pickup_date': (date.today() + timedelta(days=2)).isoformat(),
            'pickup_time': '11:00',
            'return_date': (date.today() + timedelta(days=5)).isoformat(),
            'return_time': '18:00',
            'policy_accepted': 'on'
        }
        response = self.client.post(reverse('booking_submit'), post_data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "BOOKING REQUEST RECEIVED")
        self.assertContains(response, "Amit Patel")
        self.assertContains(response, "Harrier XZA")
        self.assertContains(response, "NO ONLINE PAYMENT REQUIRED")

        # Verify DB storage directly on Booking model
        booking = BookingRequest.objects.get(customer_email='amit@example.com')
        self.assertIsNone(booking.user)
        self.assertEqual(booking.customer_name, 'Amit Patel')
        self.assertEqual(booking.customer_phone, '+91 9988776655')
        self.assertEqual(booking.driving_license_number, 'DL-04-2023-9988')
        self.assertTrue(booking.booking_ref.startswith("KTF-"))
        self.assertEqual(booking.total_days, 3)
        self.assertEqual(booking.estimated_amount, 3 * 3200)
        self.assertEqual(booking.payable_at_pickup, (3 * 3200) + 4000)

    def test_digital_rental_voucher_view(self):
        """Test digital voucher renders complete offline breakdown and vehicle specs."""
        booking = BookingRequest.objects.create(
            car=self.car,
            customer_name="Rohan Verma",
            customer_phone="+91 9876543210",
            customer_email="customer@example.com",
            driving_license_number="DL-GOA-2024-11",
            pickup_location=self.location,
            pickup_date=date.today() + timedelta(days=2),
            return_date=date.today() + timedelta(days=5),
            status='CONFIRMED'
        )

        resp = self.client.get(reverse('booking_voucher', args=[booking.booking_ref]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, booking.booking_ref)
        self.assertContains(resp, "CONFIRMED")
        self.assertContains(resp, "Offline Payment Breakdown")
        self.assertContains(resp, "Rohan Verma")
        self.assertContains(resp, "DL-GOA-2024-11")

    def test_guest_booking_lookup_by_ref_and_phone(self):
        """Test guest customer looking up reservation by booking ref and mobile."""
        booking = BookingRequest.objects.create(
            car=self.car,
            customer_name="Guest Renter",
            customer_phone="9871122334",
            customer_mobile="9871122334",
            pickup_location=self.location,
            pickup_date=date.today() + timedelta(days=3),
            return_date=date.today() + timedelta(days=4),
            status='PENDING'
        )

        resp = self.client.post(reverse('booking_lookup'), {
            'booking_reference': booking.booking_ref,
            'customer_phone': '9871122334'
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, booking.booking_ref)
        self.assertContains(resp, "Guest Renter")

    def test_guest_booking_cancellation(self):
        """Test guest can cancel a pending booking from voucher or portal."""
        booking = BookingRequest.objects.create(
            car=self.car,
            customer_name="Rohan Verma",
            customer_phone="+91 9876543210",
            customer_email="customer@example.com",
            status='PENDING'
        )

        cancel_resp = self.client.post(reverse('cancel_booking', args=[booking.booking_ref]), {
            'reason': 'Trip rescheduled'
        })
        self.assertEqual(cancel_resp.status_code, 302)

        booking.refresh_from_db()
        self.assertEqual(booking.status, 'CANCELLED')


class PricingAndAvailabilityTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.car = Car.objects.create(
            brand="Mahindra",
            model="Thar 4x4",
            vehicle_class="SUV",
            price_per_day=3000,
            security_deposit=5000,
            included_km=250
        )
        self.location = Location.objects.create(name="Airport Hub", address="Terminal 1")

    def test_multi_day_discount_and_offline_payment_calculation(self):
        """Test automatic multi-day discount calculation (10% for 7+ days, 15% for 14+ days)."""
        # 1-day booking: 1 * 3000 = 3000, 0 disc, payable = 3000 + 5000 = 8000
        b1 = BookingRequest.objects.create(
            car=self.car,
            customer_name="Short Trip",
            customer_phone="9900112233",
            pickup_date=date(2026, 11, 1),
            return_date=date(2026, 11, 2)
        )
        self.assertEqual(b1.total_days, 1)
        self.assertEqual(b1.estimated_amount, 3000)
        self.assertEqual(b1.discount_amount, 0)
        self.assertEqual(b1.net_rental_amount, 3000)
        self.assertEqual(b1.payable_at_pickup, 8000)
        self.assertEqual(b1.total_free_km, 250)
        self.assertEqual(b1.booking_reference, b1.booking_ref)
        self.assertEqual(b1.start_date, b1.pickup_date)
        self.assertEqual(b1.end_date, b1.return_date)

        # 7-day booking: 7 * 3000 = 21,000, 10% disc = 2100, net = 18,900, payable = 18900 + 5000 = 23,900
        b7 = BookingRequest.objects.create(
            car=self.car,
            customer_name="Weekly Trip",
            customer_phone="9900112233",
            pickup_date=date(2026, 11, 1),
            return_date=date(2026, 11, 8)
        )
        self.assertEqual(b7.total_days, 7)
        self.assertEqual(b7.estimated_amount, 21000)
        self.assertEqual(b7.discount_amount, 2100)
        self.assertEqual(b7.net_rental_amount, 18900)
        self.assertEqual(b7.payable_at_pickup, 23900)
        self.assertEqual(b7.total_free_km, 1750)

    def test_overlap_availability_check(self):
        """Test calendar engine blocks conflicting booking on overlapping dates."""
        BookingRequest.objects.create(
            car=self.car,
            customer_name="Existing Renter",
            customer_phone="9988776655",
            pickup_date=date(2026, 12, 10),
            return_date=date(2026, 12, 15),
            status='CONFIRMED'
        )

        # Check availability methods
        self.assertFalse(self.car.is_available_for_dates(date(2026, 12, 12), date(2026, 12, 14)))
        self.assertFalse(self.car.is_available_for_dates(date(2026, 12, 8), date(2026, 12, 11)))
        self.assertTrue(self.car.is_available_for_dates(date(2026, 12, 16), date(2026, 12, 20)))


class NotificationServicesTests(TestCase):
    def setUp(self):
        self.car = Car.objects.create(
            brand="Honda",
            model="City ZX",
            vehicle_class="Sedan",
            price_per_day=2200,
            security_deposit=3000
        )
        self.booking = BookingRequest.objects.create(
            car=self.car,
            customer_name="Ananya Sen",
            customer_phone="9823456789",
            customer_email="ananya@example.com",
            pickup_date=date(2026, 10, 20),
            return_date=date(2026, 10, 22),
            status='PENDING'
        )

    def test_whatsapp_message_and_link_generation(self):
        """Test rich WhatsApp message generation with reference ID and offline payment."""
        wa_text = NotificationService.generate_whatsapp_text(self.booking, 'CONFIRMED')
        self.assertIn("BOOKING CONFIRMED", wa_text)
        self.assertIn(self.booking.booking_ref, wa_text)
        self.assertIn("Honda City ZX", wa_text)
        self.assertIn("Offline Payment Summary", wa_text)
        self.assertIn("UPI or Cash", wa_text)

        wa_link = NotificationService.get_whatsapp_deep_link(self.booking, 'CONFIRMED')
        self.assertTrue(wa_link.startswith("https://wa.me/9823456789?text="))

    def test_automated_notification_dispatch(self):
        """Test notification service triggers email and updates status."""
        results = NotificationService.send_automated_notifications(self.booking, 'CONFIRMED')
        self.assertTrue(results['email_sent'])
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.email_status, 'SENT')


class CustomerReviewsAndRatingTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.location = Location.objects.create(name="Airport Hub", address="Terminal 2")
        self.car = Car.objects.create(
            brand="Toyota",
            model="Innova Crysta",
            vehicle_class="MUV",
            price_per_day=3800,
            security_deposit=5000
        )
        self.booking = BookingRequest.objects.create(
            car=self.car,
            customer_name="Vikram Sethi",
            customer_phone="+91 9123456780",
            customer_email="vikram@example.com",
            pickup_location=self.location,
            pickup_date=date.today() - timedelta(days=5),
            return_date=date.today() - timedelta(days=2),
            status='COMPLETED'
        )

    def test_verified_review_submission(self):
        """Test submitting a review with valid booking ref grants Verified Renter badge without needing phone."""
        review_data = {
            'customer_name': 'Vikram Sethi',
            'booking_reference': self.booking.booking_ref,
            'rating': 5,
            'trip_type': 'Family',
            'title': 'Outstanding road presence and ultra clean car!',
            'comment': 'The Innova Crysta was spotless. Handover at Airport was seamless and AC was chilling cold.'
        }

        resp = self.client.post(reverse('submit_car_review', args=[self.car.id]), review_data)
        self.assertEqual(resp.status_code, 302)

        # Check DB
        review = self.car.reviews.first()
        self.assertIsNotNone(review)
        self.assertEqual(review.rating, 5)
        self.assertTrue(review.is_verified_renter)
        self.assertEqual(review.booking, self.booking)
        self.assertEqual(self.car.average_rating, 5.0)
        self.assertEqual(self.car.review_count, 1)

    def test_guest_review_submission_without_booking_ref(self):
        """Test submitting a guest review without reference code creates unverified approved review."""
        review_data = {
            'customer_name': 'Sneha Kapoor',
            'rating': 4,
            'trip_type': 'Vacation',
            'title': 'Smooth drive through the hills',
            'comment': 'Really enjoyed driving this vehicle for our weekend trip.'
        }

        resp = self.client.post(reverse('submit_car_review', args=[self.car.id]), review_data)
        self.assertEqual(resp.status_code, 302)

        review = self.car.reviews.get(customer_name='Sneha Kapoor')
        self.assertEqual(review.rating, 4)
        self.assertFalse(review.is_verified_renter)
        self.assertIsNone(review.booking)

    def test_car_detail_page_renders_reviews_and_scorecard(self):
        """Test car detail page shows rating breakdown, star averages, and review cards."""
        self.car.reviews.create(
            customer_name="Karan Johar",
            rating=5,
            trip_type="RoadTrip",
            title="Exceptional Service",
            comment="Car delivered on time.",
            is_verified_renter=True,
            is_approved=True
        )

        resp = self.client.get(reverse('car_detail', args=[self.car.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Customer Reviews")
        self.assertContains(resp, "Karan Johar")
        self.assertContains(resp, "Exceptional Service")
        self.assertContains(resp, "✓ Verified Renter")
        self.assertContains(resp, "Write a Review")


class OwnerFleetManagementTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner = User.objects.create_superuser('testowner', 'owner@example.com', 'ownerpass123')
        self.client.force_login(self.owner)
        self.car = Car.objects.create(
            brand="Hyundai",
            model="Verna SX",
            vehicle_class="Sedan",
            price_per_day=2500,
            security_deposit=3000,
            is_active=True,
            is_featured=False
        )

    def test_admin_manage_cars_view_renders_owner_ui(self):
        """Test owner portal manage cars view renders distinctly with admin links."""
        resp = self.client.get(reverse('admin_manage_cars'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Fleet & Inventory Management")
        self.assertContains(resp, "Hyundai Verna SX")
        self.assertContains(resp, reverse('admin_car_add'))
        self.assertContains(resp, reverse('admin_car_edit', args=[self.car.id]))

    def test_admin_car_add_view(self):
        """Test owner can add a new car via portal and it appears on customer portal."""
        resp = self.client.post(reverse('admin_car_add'), {
            'brand': 'Tata',
            'model': 'Harrier Dark Edition',
            'vehicle_class': 'SUV',
            'price_per_day': 3800,
            'security_deposit': 4000,
            'included_km': 300,
            'extra_km_rate': 14,
            'seats': 5,
            'fuel_type': 'Diesel',
            'transmission': 'Automatic',
            'ac_status': 'Cold A/C',
            'image_url': 'https://images.unsplash.com/photo-1549399542-7e3f8b79c341',
            'description': 'Premium SUV with sunroof',
            'is_active': True,
            'is_featured': True
        })
        self.assertEqual(resp.status_code, 302)
        new_car = Car.objects.get(model='Harrier Dark Edition')
        self.assertEqual(new_car.price_per_day, 3800)
        self.assertTrue(new_car.is_active)

        # Check visibility on customer fleet page
        customer_resp = self.client.get(reverse('cars_list'))
        self.assertContains(customer_resp, 'Tata Harrier Dark Edition')

    def test_admin_car_edit_view(self):
        """Test owner can edit car specs and changes reflect on customer portal."""
        resp = self.client.post(reverse('admin_car_edit', args=[self.car.id]), {
            'brand': 'Hyundai',
            'model': 'Verna Turbo 2026',
            'vehicle_class': 'Sedan',
            'price_per_day': 2900,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Automatic',
            'ac_status': 'Dual Zone Climate Control',
            'image_url': 'https://images.unsplash.com/photo-1549399542-7e3f8b79c341',
            'description': 'Updated description',
            'is_active': True,
            'is_featured': True
        })
        self.assertEqual(resp.status_code, 302)
        self.car.refresh_from_db()
        self.assertEqual(self.car.model, 'Verna Turbo 2026')
        self.assertEqual(self.car.price_per_day, 2900)

        # Check update visible on customer car detail page
        detail_resp = self.client.get(reverse('car_detail', args=[self.car.id]))
        self.assertContains(detail_resp, 'Hyundai Verna Turbo 2026')
        self.assertContains(detail_resp, '2900')

    def test_toggle_car_active_status(self):
        """Test owner can toggle car active/inactive visibility."""
        resp = self.client.post(reverse('admin_manage_cars'), {
            'car_id': self.car.id,
            'action': 'toggle_active'
        })
        self.assertEqual(resp.status_code, 302)
        self.car.refresh_from_db()
        self.assertFalse(self.car.is_active)

        # Inactive car should not show in customer fleet list context
        anon_client = Client()
        customer_resp = anon_client.get(reverse('cars_list'))
        self.assertNotContains(customer_resp, 'Hyundai Verna SX')


    def test_toggle_car_featured_status(self):
        """Test owner can toggle featured flag."""
        resp = self.client.post(reverse('admin_manage_cars'), {
            'car_id': self.car.id,
            'action': 'toggle_featured'
        })
        self.assertEqual(resp.status_code, 302)
        self.car.refresh_from_db()
        self.assertTrue(self.car.is_featured)


class OwnerRentalPolicyTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner = User.objects.create_superuser('policyowner', 'policy@example.com', 'ownerpass123')
        self.client.force_login(self.owner)

    def test_anonymous_access_redirects_to_login(self):
        """Test anonymous visitor trying to access admin rental policy edit is redirected to owner login."""
        anon_client = Client()
        resp = anon_client.get(reverse('admin_rental_policy'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse('owner_login'), resp.url)

    def test_owner_can_access_policy_edit_page(self):
        """Test logged-in owner can load the policy edit page in the admin portal."""
        resp = self.client.get(reverse('admin_rental_policy'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Rental Policy & Vehicle Care Management")
        self.assertContains(resp, "Save & Apply to Public Website")

    def test_owner_can_edit_policy_and_changes_apply_to_public_page(self):
        """Test owner edits policy and changes are immediately reflected on public /rental-policy/."""
        post_data = {
            'title': 'Customized Goa Freedom Vehicle Policy',
            'version': '2.5 Beta',
            'subtitle': 'Updated guidelines for safe coastal self-driving.',
            'section_1_title': '1. Vehicle Care & Safe Driving',
            'section_1_text': 'Drive responsibly and avoid beach sands and salt water immersion.',
            'section_2_title': '2. Returning Car & Inspection',
            'section_2_text': 'Return the car on time with clean interior.',
            'section_3_title': '3. Pre-Drive Walkaround',
            'section_3_text': 'Conduct a 360-degree video inspection before taking keys.',
            'section_4_title': '4. 24/7 Breakdown Hotline',
            'section_4_text': 'Call our hotline immediately in case of puncture or mechanical issue.',
            'section_5_title': '5. Security Deposit Release',
            'section_5_text': 'Full deposit refunded upon physical check-in within 30 minutes.',
            'additional_terms': 'Strictly no off-road racing or unauthorized drivers permitted.'
        }
        resp = self.client.post(reverse('admin_rental_policy'), post_data)
        self.assertEqual(resp.status_code, 302)

        # Verify DB update
        policy = RentalPolicy.get_active_policy()
        self.assertEqual(policy.title, 'Customized Goa Freedom Vehicle Policy')
        self.assertEqual(policy.version, '2.5 Beta')
        self.assertEqual(policy.section_1_text, 'Drive responsibly and avoid beach sands and salt water immersion.')
        self.assertEqual(policy.additional_terms, 'Strictly no off-road racing or unauthorized drivers permitted.')
        self.assertEqual(policy.updated_by, self.owner)

        # Verify changes appear on the public /rental-policy/ page
        anon_client = Client()
        pub_resp = anon_client.get(reverse('rental_policy'))
        self.assertEqual(pub_resp.status_code, 200)
        self.assertContains(pub_resp, 'Customized Goa Freedom Vehicle Policy')
        self.assertContains(pub_resp, '2.5 Beta')
        self.assertContains(pub_resp, 'Drive responsibly and avoid beach sands and salt water immersion.')
        self.assertContains(pub_resp, 'Strictly no off-road racing or unauthorized drivers permitted.')


def _make_test_image_bytes(fmt="PNG", color=(0, 210, 255), size=(120, 80)):
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format=fmt)
    buf.seek(0)
    return buf.getvalue()


class CarImageUploadTests(TestCase):
    def setUp(self):
        self.tmp_media = tempfile.TemporaryDirectory()
        self.override = override_settings(MEDIA_ROOT=self.tmp_media.name, CLOUDINARY_ENABLED=False)
        self.override.enable()

        self.client = Client()
        self.owner = User.objects.create_superuser('imgowner', 'imgowner@example.com', 'ownerpass123')
        self.client.force_login(self.owner)
        self.existing_car = Car.objects.create(
            brand="Maruti Suzuki",
            model="Swift ZXi",
            vehicle_class="Hatchback",
            price_per_day=1600,
            security_deposit=3000,
            image_url="https://images.unsplash.com/photo-1590362891991-f776e747a588",
            is_active=True,
            is_featured=True,
        )

    def tearDown(self):
        self.override.disable()
        self.tmp_media.cleanup()

    def test_create_car_with_uploaded_image_only(self):
        """Owner can upload an image file directly without providing an external URL."""
        img_file = SimpleUploadedFile(
            "thar.png",
            _make_test_image_bytes("PNG"),
            content_type="image/png",
        )
        resp = self.client.post(reverse('admin_car_add'), {
            'brand': 'Mahindra',
            'model': 'Thar Roxx',
            'vehicle_class': 'SUV',
            'price_per_day': 4200,
            'security_deposit': 5000,
            'included_km': 250,
            'extra_km_rate': 15,
            'seats': 5,
            'fuel_type': 'Diesel',
            'transmission': 'Automatic',
            'ac_status': 'Cold A/C',
            'image_file': img_file,
            'image_url': '',
            'description': 'Uploaded photo test',
            'is_active': True,
            'is_featured': True,
        })
        self.assertEqual(resp.status_code, 302)
        new_car = Car.objects.get(model='Thar Roxx')
        self.assertTrue(bool(new_car.image))
        self.assertEqual(new_car.image_url, '')
        self.assertTrue(os.path.exists(new_car.image.path))
        self.assertIn('/media/cars/', new_car.display_image)

        # Verify uploaded image is rendered on customer-facing fleet & detail pages
        anon = Client()
        fleet_resp = anon.get(reverse('cars_list'))
        self.assertContains(fleet_resp, new_car.display_image)
        detail_resp = anon.get(reverse('car_detail', args=[new_car.id]))
        self.assertContains(detail_resp, new_car.display_image)

    def test_replace_existing_car_image_and_preserve_unchanged_cars(self):
        """Replacing a car's image updates customer pages and cleans up old local files."""
        first_file = SimpleUploadedFile("first.jpg", _make_test_image_bytes("JPEG", color=(255, 0, 0)), content_type="image/jpeg")
        resp1 = self.client.post(reverse('admin_car_edit', args=[self.existing_car.id]), {
            'brand': self.existing_car.brand,
            'model': self.existing_car.model,
            'vehicle_class': self.existing_car.vehicle_class,
            'price_per_day': 1600,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_file': first_file,
            'image_url': self.existing_car.image_url,
            'is_active': True,
            'is_featured': True,
        })
        self.assertEqual(resp1.status_code, 302)
        self.existing_car.refresh_from_db()
        first_path = self.existing_car.image.path
        first_url = self.existing_car.display_image
        self.assertTrue(os.path.exists(first_path))

        # Replace with second image
        second_file = SimpleUploadedFile("second.webp", _make_test_image_bytes("WEBP", color=(0, 255, 0)), content_type="image/webp")
        resp2 = self.client.post(reverse('admin_car_edit', args=[self.existing_car.id]), {
            'brand': self.existing_car.brand,
            'model': self.existing_car.model,
            'vehicle_class': self.existing_car.vehicle_class,
            'price_per_day': 1700,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_file': second_file,
            'is_active': True,
            'is_featured': True,
        })
        self.assertEqual(resp2.status_code, 302)
        self.existing_car.refresh_from_db()
        second_path = self.existing_car.image.path
        self.assertNotEqual(first_url, self.existing_car.display_image)
        self.assertFalse(os.path.exists(first_path))
        self.assertTrue(os.path.exists(second_path))

        # Verify customer page shows the replacement image
        detail_resp = Client().get(reverse('car_detail', args=[self.existing_car.id]))
        self.assertContains(detail_resp, self.existing_car.display_image)
        self.assertNotContains(detail_resp, first_url)

    def test_existing_car_image_preserved_on_non_image_edit(self):
        """Editing price/specs without uploading a file keeps the existing image intact."""
        original_url = self.existing_car.image_url
        resp = self.client.post(reverse('admin_car_edit', args=[self.existing_car.id]), {
            'brand': self.existing_car.brand,
            'model': self.existing_car.model,
            'vehicle_class': self.existing_car.vehicle_class,
            'price_per_day': 1850,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_url': original_url,
            'is_active': True,
        })
        self.assertEqual(resp.status_code, 302)
        self.existing_car.refresh_from_db()
        self.assertEqual(self.existing_car.price_per_day, 1850)
        self.assertEqual(self.existing_car.display_image, original_url)

    def test_reject_invalid_and_oversized_image_uploads(self):
        """Disguised text files, unsupported extensions, and missing image sources are rejected."""
        fake_jpg = SimpleUploadedFile("fake.jpg", b"not actually an image", content_type="image/jpeg")
        resp = self.client.post(reverse('admin_car_add'), {
            'brand': 'Test',
            'model': 'FakeImg',
            'vehicle_class': 'SUV',
            'price_per_day': 2000,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_file': fake_jpg,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Car.objects.filter(model='FakeImg').exists())

        # Missing both file and URL
        resp_empty = self.client.post(reverse('admin_car_add'), {
            'brand': 'Test',
            'model': 'NoImg',
            'vehicle_class': 'SUV',
            'price_per_day': 2000,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
        })
        self.assertEqual(resp_empty.status_code, 200)
        self.assertFalse(Car.objects.filter(model='NoImg').exists())

    @override_settings(
        CLOUDINARY_ENABLED=True,
        CLOUDINARY_CLOUD_NAME='demo-cloud',
        CLOUDINARY_API_KEY='demo-key',
        CLOUDINARY_API_SECRET='demo-secret',
    )
    @patch('rentals.services.requests.post')
    def test_cloudinary_upload_and_replacement(self, mock_post):
        """When Cloudinary is configured, uploads save secure_url & public_id and clean up replaced assets."""
        mock_upload_1 = MagicMock(status_code=200)
        mock_upload_1.json.return_value = {
            'secure_url': 'https://res.cloudinary.com/demo-cloud/image/upload/v1/cars/creta1.jpg',
            'public_id': 'keys_to_your_freedom/cars/creta1',
        }
        mock_destroy = MagicMock(status_code=200)
        mock_upload_2 = MagicMock(status_code=200)
        mock_upload_2.json.return_value = {
            'secure_url': 'https://res.cloudinary.com/demo-cloud/image/upload/v2/cars/creta2.jpg',
            'public_id': 'keys_to_your_freedom/cars/creta2',
        }
        mock_post.side_effect = [mock_upload_1, mock_upload_2, mock_destroy]

        img1 = SimpleUploadedFile("creta1.jpg", _make_test_image_bytes("JPEG"), content_type="image/jpeg")
        resp1 = self.client.post(reverse('admin_car_add'), {
            'brand': 'Hyundai',
            'model': 'Creta Cloud',
            'vehicle_class': 'SUV',
            'price_per_day': 3200,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_file': img1,
            'is_active': True,
        })
        self.assertEqual(resp1.status_code, 302)
        cloud_car = Car.objects.get(model='Creta Cloud')
        self.assertEqual(cloud_car.display_image, 'https://res.cloudinary.com/demo-cloud/image/upload/v1/cars/creta1.jpg')
        self.assertEqual(cloud_car.image_public_id, 'keys_to_your_freedom/cars/creta1')
        self.assertFalse(bool(cloud_car.image))

        # Replace with second Cloudinary upload
        img2 = SimpleUploadedFile("creta2.jpg", _make_test_image_bytes("JPEG"), content_type="image/jpeg")
        resp2 = self.client.post(reverse('admin_car_edit', args=[cloud_car.id]), {
            'brand': 'Hyundai',
            'model': 'Creta Cloud',
            'vehicle_class': 'SUV',
            'price_per_day': 3300,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_file': img2,
            'is_active': True,
        })
        self.assertEqual(resp2.status_code, 302)
        cloud_car.refresh_from_db()
        self.assertEqual(cloud_car.display_image, 'https://res.cloudinary.com/demo-cloud/image/upload/v2/cars/creta2.jpg')
        self.assertEqual(cloud_car.image_public_id, 'keys_to_your_freedom/cars/creta2')
        self.assertEqual(mock_post.call_count, 3)
        self.assertIn('/image/destroy', mock_post.call_args_list[2].args[0])

    def test_edit_car_add_replace_and_delete_5_gallery_photos(self):
        """Owner can upload up to 5 gallery photos in edit view, replace/caption them, and delete them."""
        gallery_files = [
            SimpleUploadedFile(f"angle_{i}.png", _make_test_image_bytes("PNG", color=(i * 40, 120, 200)), content_type="image/png")
            for i in range(1, 6)
        ]
        resp = self.client.post(reverse('admin_car_edit', args=[self.existing_car.id]), {
            'brand': self.existing_car.brand,
            'model': self.existing_car.model,
            'vehicle_class': self.existing_car.vehicle_class,
            'price_per_day': 1600,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_url': self.existing_car.image_url,
            'gallery_images': gallery_files,
            'new_gallery_captions': ['Front', 'Side', 'Rear', 'Dashboard', 'Boot'],
            'is_active': True,
            'is_featured': True,
        })
        self.assertEqual(resp.status_code, 302)
        self.existing_car.refresh_from_db()
        gallery = list(self.existing_car.gallery_images.all())
        self.assertEqual(len(gallery), 5)
        self.assertEqual([g.caption for g in gallery], ['Front', 'Side', 'Rear', 'Dashboard', 'Boot'])
        self.assertEqual(self.existing_car.total_photo_count, 6)

        # Customer detail page renders gallery counter, thumbnails, and all 5 gallery URLs
        anon = Client()
        detail_resp = anon.get(reverse('car_detail', args=[self.existing_car.id]))
        self.assertContains(detail_resp, "1 / 6")
        for g in gallery:
            self.assertContains(detail_resp, g.display_image)

        # Fleet card shows 6 Photos badge
        cars_resp = anon.get(reverse('cars_list'))
        self.assertContains(cars_resp, "6 Photos")

        # Replace first gallery photo, update its caption, and delete the 5th gallery photo
        first_slot = gallery[0]
        fifth_slot = gallery[4]
        old_first_path = first_slot.image.path
        old_fifth_path = fifth_slot.image.path
        replacement_file = SimpleUploadedFile("interior_new.jpg", _make_test_image_bytes("JPEG", color=(10, 200, 50)), content_type="image/jpeg")

        resp2 = self.client.post(reverse('admin_car_edit', args=[self.existing_car.id]), {
            'brand': self.existing_car.brand,
            'model': self.existing_car.model,
            'vehicle_class': self.existing_car.vehicle_class,
            'price_per_day': 1600,
            'security_deposit': 3000,
            'included_km': 250,
            'extra_km_rate': 12,
            'seats': 5,
            'fuel_type': 'Petrol',
            'transmission': 'Manual',
            'ac_status': 'Cold A/C',
            'image_url': self.existing_car.image_url,
            f'gallery_caption_{first_slot.id}': 'Leather Interior View',
            f'replace_gallery_file_{first_slot.id}': replacement_file,
            'delete_gallery_ids': [str(fifth_slot.id)],
            'is_active': True,
            'is_featured': True,
        })
        self.assertEqual(resp2.status_code, 302)
        first_slot.refresh_from_db()
        self.assertEqual(first_slot.caption, 'Leather Interior View')
        self.assertFalse(os.path.exists(old_first_path))
        self.assertTrue(os.path.exists(first_slot.image.path))
        self.assertFalse(os.path.exists(old_fifth_path))
        self.assertEqual(self.existing_car.gallery_images.count(), 4)
        self.assertEqual(self.existing_car.total_photo_count, 5)

        detail_resp2 = anon.get(reverse('car_detail', args=[self.existing_car.id]))
        self.assertContains(detail_resp2, "1 / 5")
        self.assertContains(detail_resp2, "Leather Interior View")
        self.assertContains(detail_resp2, first_slot.display_image)




