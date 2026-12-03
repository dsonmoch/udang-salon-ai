# Udang Unisex Salon — AI Customer Retention & Check-In System

A lightweight, full-stack reception check-in, billing, and automated customer retention system built for **Udang Unisex Salon**. Designed for 10-second counter entry, it captures client details, handles Cash/UPI QR checkout, and triggers automated post-visit WhatsApp thank-you messages, Google review links, Instagram follow prompts, and AI-segmented seasonal offers.

### Core Features
- **10-Second Reception Check-In & Billing:** Mobile/tablet-first webform with gender-filtered service menus, custom pricing overrides, and instant UPI QR code generation.
- **Automated Post-Visit Follow-Ups:** Schedules personalized WhatsApp thank-you messages with direct Google Business Profile review and Instagram links 45 minutes post-visit.
- **AI Re-Engagement & Offer Engine:** Uses SQLite visit history and an LLM workflow to draft non-repetitive seasonal offers and service-cycle reminders.
- **Zero-SaaS Architecture:** Built with Python 3.12, FastAPI, SQLite, APScheduler, and the official Meta WhatsApp Cloud API.
