# Comp

The competition section: `/comp` for people, `/api/comp` for the API. It sits beside the rest of the app. Outside this folder it needs two lines at the end of `app.py`, one menu link in `templates/base.html`, a check in `read_event_form()` and `event_edit()` so competitions are only added and edited here, and a link on `templates/event.html`.

| File | Contents |
| --- | --- |
| `schema.py` | Comp's own tables. They point at `members` and `events`. |
| `logic.py` | Rules and saving, shared by the pages and the API |
| `carpool.py`, `rooms.py`, `packing.py`, `inventory.py`, `matches.py` | Carpool, hotel room, packing, inventory and match rules, shared the same way |
| `tba.py` | Gets teams, matches and rankings from The Blue Alliance, in the background |
| `pages.py`, `templates/comp/` | The `/comp` pages |
| `api.py` | The `/api/comp` endpoints, described at `/api/comp/openapi.json` |
| `static/` | CSS and JavaScript loaded only on Comp pages |
| `host.py` | Gives these files access to the dashboard's helpers |

- A competition is one event per day, all of type "competition". The Comp form creates those events and keeps their title, times and location up to date, with a one-line description. The full details stay on the Comp page. Editing keeps the same events, so plans and attendance stay.
- Each day is load-in and practice (at most one) or matches, and says who it's for. That starts as leadership only for load-in and everyone for matches, can be changed per day, and is stored as the event's audience.
- Plans (coming, late, not coming) stay in the existing `rsvps` table, which Comp only reads.
- Removing a day deletes its event, unless attendance was already taken. Deleting a competition deletes all its events.
- If one of its events is deleted on the dashboard, the day keeps its date and people who can edit see a warning.
- Captains, leadership and subteam leads can edit. Only captains can delete a competition. Everyone signed in can view.
- Carpool: captains add trips, each for one competition day. That day's event and people's plans for it say who needs a ride; carpool never changes them. Drivers are adult mentors (mentor role, no school grade), who can see every trip. Student mentors can't drive.
- Nobody can be in two cars on a trip, and a car can't be overfilled: seats are taken one at a time inside a database lock. If a car is cancelled or gets smaller, its riders stay on the trip without a seat and show up under "Needs attention".
- Pickup spots, meeting places, car notes and rider names are only for people on the trip, adult mentors and captains.
- Rooms are for overnight competitions. Only captains can see or change them, on the pages and in the API. Switching to "Drive each day" hides the rooms but keeps them. A room with both adult mentors and students shows a warning.
- Packing: the standard list is copied into a competition, and the two never change each other. Everyone can check things off as packed and, once the competition starts, back home. Leadership edits the lists, picks who packs what, and marks things used or lost. That can also take them off an inventory item, only when whoever marks it says so, and undoing puts them back.
- Inventory: quantities change only through `_change()` in `inventory.py`, which writes the history too. Everyone can use, add and ask for things. Leadership edits items, corrects counts, imports and moves orders along. Only captains delete an item. An order goes from needed to ordered to arrived, and adds to the stock once, when it arrives.
- Matches: pages always show saved data. While one is open, the server updates it from The Blue Alliance (every 2 minutes during a competition, less often otherwise). Someone in leadership can add or correct matches and teams. That's stored apart from The Blue Alliance's data, wins over it, and is never overwritten. An update hides what The Blue Alliance no longer lists and deletes nothing.
- Importing a spreadsheet shows a preview first. Nothing is stored until it's confirmed, and items already listed are skipped.
- A day with a carpool trip can't be removed until the trip is deleted.
- Anyone in leadership can be given a pit shift. When nobody has one, the page says to find anyone in leadership.

Tests: `docker run --rm --entrypoint python memberdashboard -m unittest discover -s tests -t .`
