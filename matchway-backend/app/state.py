import os
import logging
from app.storage.notifications import NotificationInbox
from app.services.shared_routing import SharedPlanner, OlaRoadProvider
from app.engine.driver_dispatch import DriverDispatcher
from app.engine.ride_service import RideService
from app.engine.virtual_spots import VirtualSpotService
from app.engine.verification import VerificationService
from app.services.ola_maps import route_distance_km
from app.services.ocr import extract_text
from app.services.face import faces_match
from app.storage import get_repository
from app.storage.profile_repo import get_profile_repository

class AppState:
    def __init__(self, repo=None):
        self.repo = get_repository(repo)
        self.notifications = NotificationInbox(":memory:" if os.getenv("MATCHWAY_STORAGE") == "memory" else os.getenv("MATCHWAY_NOTIFICATION_DB", "notifications.sqlite3"))
        self.transactional = None
        if hasattr(self.repo, "client") and self.repo.__class__.__name__ == "SupabaseRepository":
            from app.storage.transactional import TransactionalStore, SupabaseInbox
            self.transactional = TransactionalStore(self.repo.client)
            self.notifications = SupabaseInbox(self.repo.client)
        self.profiles = get_profile_repository()
        self.dispatcher = DriverDispatcher()
        self.rides = RideService(self.dispatcher, planner=SharedPlanner(OlaRoadProvider())
                                 if os.getenv("MATCHWAY_DYNAMIC_ROUTING") == "1" else None)
        logging.getLogger("uvicorn.error").info("matching startup: dynamic=%s", self.rides.planner is not None)
        self.spots = VirtualSpotService()
        self.verification = VerificationService()
        self.ocr = extract_text
        self.face = faces_match
        self.routing = route_distance_km



        # Load from repository
        try:
            drivers = self.repo.load_drivers()
            for d in drivers:
                self.dispatcher.update_driver(d)

            spots = self.repo.load_spots()
            for sid, name, lat, lon in spots:
                self.spots.add_spot(sid, name, lat, lon)
        except Exception as e:
            print(f"Warning: Failed to load state from repo: {e}")

        # Rebuild every rider's and driver's EMA rating by replaying the saved reviews in order.
        # (Ratings are not stored as a number: the same reviews always give the same score.)
        try:
            for r in self.repo.load_reviews():
                try:
                    self.rides.reviews.submit_review(r["reviewer_id"], r["target_id"], int(r["stars"]))
                except (ValueError, KeyError, TypeError):
                    pass   # an old or broken row must not stop the server
        except Exception as e:
            print(f"Warning: Could not load reviews: {e}")

current = AppState()

def reset(repo=None):
    global current
    current = AppState(repo=repo)
