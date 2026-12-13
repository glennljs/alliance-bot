import { useState } from "react";
import { ChevronRight, MapPin, Plus } from "lucide-react";
import {
  type Props,
  type Session,
  type Save,
  type Reply,
  lookup,
  date,
  labels,
  eligible,
} from "./core";
import { Badge, Name, note } from "./Matrix";

export function Sessions({ data: d, open }: Props) {
  const get = lookup(d);
  return (
    <section className="scroll">
      {d.role === "admin" && (
        <button className="primary" onClick={() => open({ type: "event" })}>
          <Plus />
          New session
        </button>
      )}
      {!d.events.length && <p>No sessions yet.</p>}
      {d.events.map((e) => (
        <button
          key={e.id}
          className="line"
          onClick={() => open({ type: "detail", session: e })}
        >
          <span>
            <b>{e.title}</b>
            <small>
              {date(e)} {e.start.slice(0, 4)} · {e.start.slice(-5)} ·{" "}
              {e.location}
            </small>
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
  session: e,
  save,
  code,
}: Props & { session: Session; save: Save; code: string }) {
  const get = lookup(d);
  const list = d.players.filter((p) => eligible(p, e));
  const attending = list.filter((p) =>
    ["yes", "limited"].includes(get(e, p.id)?.answer || ""),
  );
  const admin = d.role === "admin";
  return (
    <>
      <h2>{e.title}</h2>
      <p>
        {date(e)} {e.start.slice(0, 4)} · {e.start.slice(-5)} ({d.timezone})
      </p>
      <p className="flex items-center gap-2">
        <MapPin size={16} />
        {e.location}
      </p>
      {e.cancelled ? (
        <b>Cancelled</b>
      ) : (
        <div className="flex gap-2 flex-wrap">
          <button
            className="primary"
            onClick={() => open({ type: "reply", session: e, reply: get(e) })}
          >
            Your RSVP · {labels[get(e)?.answer || ""]}
          </button>
          {admin && (
            <button onClick={() => open({ type: "event", session: e })}>
              Edit session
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
  session: e,
  reply: r,
  save,
}: {
  session: Session;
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
        {date(e)} · {e.start.slice(-5)} · {e.title}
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
  session: e,
  zone,
  save,
}: {
  session?: Session;
  zone: string;
  save: Save;
}) {
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        save({
          kind: "event",
          id: e?.id,
          version: e?.version,
          ...Object.fromEntries(new FormData(event.currentTarget)),
        });
      }}
    >
      <h2>{e ? "Edit" : "New"} session</h2>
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
        Location
        <input
          name="location"
          maxLength={60}
          required
          defaultValue={e?.location}
        />
      </label>
      <button className="primary">Save session</button>
      {e && (
        <button
          type="button"
          className="danger"
          onClick={() =>
            confirm("Cancel this session for everyone?") &&
            save({ kind: "cancel", event: e.id, version: e.version })
          }
        >
          Cancel session
        </button>
      )}
    </form>
  );
}
