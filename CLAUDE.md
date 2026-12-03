Read the root CLAUDE.md and preserve all its existing instructions.

We are extending MatchWay with Dynamic Routing, road-based dynamic matching, multi-stop shared rides, individual fare calculation, coloured route segments, and passenger cancellation handling.


# MatchWay (Campus Ride Match & Share System)

Students request an on-demand shared ride (cab/auto/bike) and are instantly
grouped with compatible peers. Two flows: Campus to Destination, and
Pickup to Campus using nearby "virtual spots".

## Tech stack (strict, do not change or add anything else)
- Frontend: React Native, Android Studio, Axios
- Backend: Python, FastAPI
- Database: Supabase
- Auth and storage: Supabase Auth + Storage
- Maps: Ola Maps API
- Verification: PyTesseract (OCR), DeepFace (face recognition)

Rules:
- Do not add any other framework, database or library without asking me first.
- Write every data structure by hand as our own class in plain Python:
  HashMap, Queue, MinHeap, KDTree, IntervalTree, Trie, BipartiteGraph.
- Do NOT use heapq, collections.deque, bisect, scipy, networkx, sklearn
  or any similar library or module for them.
- Put each data structure in its own file in matchway-backend/app/engine/.
- Add a short comment at the top of each file explaining how the structure works.
- Always verify with "python -m pytest" from the matchway-backend folder. Never run test files directly with python, because that skips tests.
Implement only the currently requested phase.

Do not implement future phases automatically.

Do not unnecessarily scan the entire repository.

Read only relevant files.

Work on the root matchway-app and matchway-backend directories. Do not modify the nested MatchWay-rider-ride-display-fix directory unless explicitly instructed.

Preserve existing dynamic matching, EMA ratings, reviews, authentication, driver dispatch, OTP, ride history and other working features.

Follow the existing manually implemented data structure rules.

Do not install new libraries without permission.

Use official Ola Maps/Krutrim API documentation. Never invent API parameters or response fields.

Never hardcode API keys.

Never substitute straight lines for actual road routes.

Write focused tests for every backend change.

Run relevant tests after each phase and report failures honestly.

Maintain a concise DYNAMIC_ROUTING_PROGRESS.md containing completed phases, changed files, decisions, test results and pending work.

Keep responses short. Do not print complete files when they can be edited directly.

Stop after completing the requested phase.

## Data structures (Python backend)
Hash map (rooms, driver state), Queue (drivers at spot), Min-heap (nearest driver),
KD-tree (200 m radius search), Interval tree (time windows), Trie (route matching),
Bipartite graph (driver-rider filtering).

## Working rules
Work only inside this folder. Build one small piece at a time and run it after each step.