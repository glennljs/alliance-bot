import { useState } from "react";
import { ChevronRight, MapPin, Plus } from "lucide-react";
import {
  type Props,
  type TeamEvent,
  type Save,
  type Reply,
  lookup,
  labels,
  participants,
  eventTypes,
  eventTime,
} from "./core";
import { Badge, Name, note } from "./Matrix";

function changeSummary(e: TeamEvent) {
  const count = new Set(e.attendance_changes?.map((c) => c.player)).size;
  return `Last-minute changes · ${count} player${count === 1 ? "" : "s"}`;
}

function leadTime(seconds: number) {
  if (seconds < 60) return `${seconds} sec before`;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return [hours && `${hours} hr`, minutes && `${minutes} min`, "before"]
    .filter(Boolean)
    .join(" ");
}

function ChangeReport({
  data,
  event,
}: {
  data: Props["data"];
  event: TeamEvent;
}) {
  if (!event.attendance_changes?.length) return null;
  const names = new Map(data.players.map((p) => [p.id, p.name]));
  const time = new Intl.DateTimeFormat("en-GB", {
    timeZone: data.timezone,
    dateStyle: "medium",
    timeStyle: "medium",
  });
  return (
    <details open>
      <summary>{changeSummary(event)}</summary>
      {event.attendance_changes.map((c) => (
        <div className="line flex-wrap" key={c.id}>
          <div>
            <b>{names.get(c.player) ?? `Player #${c.player}`}</b>
            <small>
              {leadTime(c.seconds_before)} · {time.format(c.changed_at * 1000)}
            </small>
          </div>
          <span className="flex items-center gap-1">
            <span className={"status " + c.previous_answer}>
              {labels[c.previous_answer]}
            </span>
            →<span className={"status " + c.answer}>{labels[c.answer]}</span>
          </span>
        </div>
      ))}
    </details>
  );
}

export function Events({ data: d, open }: Props) {
  const get = lookup(d);
  return (
    <section className="scroll">
      {d.role === "admin" && (
        <button className="primary" onClick={() => open({ type: "event" })}>
          <Plus />
          New event
        </button>
      )}
      {!d.events.length && <p>No events yet.</p>}
      {d.events.map((e) => (
        <button
          key={e.id}
          className="line"
          onClick={() => open({ type: "detail", event: e })}
        >
          <span>
            <b>{e.title}</b>
            {e.title !== e.event_type && <small>{e.event_type}</small>}
            <small>
              {eventTime(e)} · {e.location}
            </small>
            {d.role === "admin" && !!e.attendance_changes?.length && (
              <small>{changeSummary(e)}</small>
            )}
          </span>
          {e.cancelled ? "Cancelled" : <Badge reply={get(e)} />}
          <ChevronRight />
        </button>
      ))}
    </section>
  );
}
export function Detail({
  data: d,
  open,
  event: e,
  save,
  code,
}: Props & { event: TeamEvent; save: Save; code: string }) {
  const get = lookup(d);
  const list = participants(d, e);
  const attending = list.filter((p) =>
    ["yes", "limited"].includes(get(e, p.id)?.answer || ""),
  );
  const admin = d.role === "admin";
  return (
    <>
      <h2>{e.title}</h2>
      {e.title !== e.event_type && <p>{e.event_type}</p>}
      {e.history?.estimated && (
        <p>Estimated roster. Membership at the event was not recorded.</p>
      )}
      <p>
        {eventTime(e)} ({d.timezone})
      </p>
      <p className="flex items-center gap-2">
        <MapPin size={16} />
        {e.location}
      </p>
      {e.description && (
        <p className="whitespace-pre-wrap wrap-anywhere">{e.description}</p>
      )}
      {e.cancelled ? (
        <b>Cancelled</b>
      ) : (
        <div className="flex gap-2 flex-wrap">
          {(!e.history || list.some((p) => p.id === d.me)) && (
            <button
              className="primary"
              onClick={() => open({ type: "reply", event: e, reply: get(e) })}
            >
              Your RSVP · {labels[get(e)?.answer || ""]}
            </button>
          )}
          {admin && (
            <button onClick={() => open({ type: "event", event: e })}>
              Edit event
            </button>
          )}
        </div>
      )}
      <p>{note(get(e))}</p>
      {admin && !e.cancelled && (
        <details>
          <summary>Guest invitations</summary>
          <button
            onClick={() =>
              save({ kind: "invite", event: e.id, version: e.version })
            }
          >
            Create single-use code
          </button>
          {code && (
            <p>
              Send this command to your guest to use in the bot chat. The code
              is shown once.<code>/join {code}</code>
            </p>
          )}
          {d.invites
            .filter((i) => i.event === e.id)
            .map((i) => (
              <div className="line" key={i.id}>
                #{i.id} ·{" "}
                {d.players.find((p) => p.id === i.player)?.name || "Unused"}
                <button
                  onClick={() =>
                    confirm("Revoke invitation?") &&
                    save({ kind: "revoke", id: i.id })
                  }
                >
                  Revoke
                </button>
              </div>
            ))}
        </details>
      )}
      {admin && <ChangeReport data={d} event={e} />}
      <h3>Attending · {e.attendees?.length ?? attending.length}</h3>
      {e.attendees ? (
        e.attendees.map((name, i) => <p key={i}>{name}</p>)
      ) : (
        <>
          <p>
            {attending.filter((p) => get(e, p.id)?.answer === "limited").length}{" "}
            limited · {list.filter((p) => get(e, p.id)?.answer === "no").length}{" "}
            no · {list.filter((p) => !get(e, p.id)?.answer).length} unanswered
          </p>
          {["yes", "limited", "no", ""].map((a) =>
            list
              .filter((p) => (get(e, p.id)?.answer || "") === a)
              .map((p) => (
                <div className="line" key={p.id}>
                  <span>
                    <Name p={p} />
                    <small>{note(get(e, p.id))}</small>
                  </span>
                  <Badge reply={get(e, p.id)} />
                </div>
              )),
          )}
        </>
      )}
    </>
  );
}
export function RSVP({
  event: e,
  reply: r,
  save,
}: {
  event: TeamEvent;
  reply?: Reply;
  save: Save;
}) {
  const [answer, choose] = useState(r?.answer || "");
  const present = answer === "yes" || answer === "limited";
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        const fields = Object.fromEntries(new FormData(event.currentTarget));
        save({
          kind: "reply",
          event: e.id,
          event_version: e.version,
          version: r?.version || 0,
          answer,
          ...fields,
        });
      }}
    >
      <h2>Your RSVP</h2>
      <p>
        {eventTime(e)} · {e.title}
      </p>
      <div className="choices">
        {Object.entries(labels).map(([key, label]) => (
          <button
            type="button"
            key={key}
            aria-pressed={answer === key}
            onClick={() => choose(key)}
          >
            {label}
          </button>
        ))}
      </div>
      {present && (
        <>
          <p>Choose 0.5 for limited participation.</p>
          <div className="flex gap-3">
            <label>
              Arrival
              <input name="arrival" type="time" defaultValue={r?.arrival} />
            </label>
            <label>
              Departure
              <input name="departure" type="time" defaultValue={r?.departure} />
            </label>
          </div>
        </>
      )}
      {answer ? (
        <label>
          Remark · visible to team members
          <textarea name="remark" maxLength={240} defaultValue={r?.remark} />
        </label>
      ) : (
        <p>Saving unanswered clears your times and remark.</p>
      )}
      <button className="primary">Save RSVP</button>
    </form>
  );
}
export function Editor({
  event: e,
  zone,
  save,
}: {
  event?: TeamEvent;
  zone: string;
  save: Save;
}) {
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        save({
          kind: "event",
          id: e?.id,
          version: e?.version,
          ...Object.fromEntries(fields),
          end: fields.get("end") || null,
        });
      }}
    >
      <h2>{e ? "Edit" : "New"} event</h2>
      <label>
        Event type
        <select name="event_type" defaultValue={e?.event_type ?? "Training"}>
          {eventTypes.map((t) => (
            <option key={t}>{t}</option>
          ))}
        </select>
      </label>
      <label>
        Title
        <input name="title" maxLength={60} required defaultValue={e?.title} />
      </label>
      <label>
        Start · {zone}
        <input
          type="datetime-local"
          name="start"
          required
          defaultValue={e?.start}
        />
      </label>
      <label>
        End · {zone} (optional)
        <input type="datetime-local" name="end" defaultValue={e?.end ?? ""} />
      </label>
      {e && (
        <p>
          Rescheduling keeps all RSVPs, arrival and departure times, and
          remarks.
        </p>
      )}
      <label>
        Location
        <input
          name="location"
          maxLength={60}
          required
          defaultValue={e?.location}
        />
      </label>
      <label>
        Description (optional)
        <textarea
          name="description"
          maxLength={500}
          defaultValue={e?.description}
        />
      </label>
      <button className="primary">Save event</button>
      {e && (
        <button
          type="button"
          className="danger"
          onClick={() =>
            confirm("Cancel this event for everyone?") &&
            save({ kind: "cancel", event: e.id, version: e.version })
          }
        >
          Cancel event
        </button>
      )}
    </form>
  );
}
