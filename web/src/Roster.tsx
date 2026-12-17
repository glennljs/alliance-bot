import { type Props, type Player, type Save, type State } from "./core";
import { Name } from "./Matrix";
import { ChevronRight } from "lucide-react";
export function Roster({ data: d, open }: Props) {
  return (
    <section className="scroll">
      <button className="primary" onClick={() => open({ type: "groups" })}>
        Manage groups
      </button>
      {[...d.players]
        .sort(
          (a, b) => Number(b.role === "pending") - Number(a.role === "pending"),
        )
        .map((p) => (
          <button
            className="line"
            key={p.id}
            onClick={() => open({ type: "player", player: p })}
          >
            <Name p={p} />
            <small>
              {p.role} · {p.active ? "active" : "inactive"}
            </small>
            <ChevronRight />
          </button>
        ))}
    </section>
  );
}
export function Groups({ data, save }: { data: State; save: Save }) {
  return (
    <>
      <h2>Groups</h2>
      <label>
        Default matrix grouping
        <select
          value={data.settings?.grouping}
          onChange={(e) =>
            save({
              kind: "grouping",
              grouping: e.target.value,
              version: data.settings?.version,
            })
          }
        >
          <option value="gender">By gender</option>
          <option value="group">By group</option>
          <option value="name">By name</option>
        </select>
      </label>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save({
            kind: "group",
            name: new FormData(e.currentTarget).get("name"),
          });
        }}
      >
        <label>
          Group name
          <input required maxLength={60} name="name" />
        </label>
        <button className="primary">Add group</button>
      </form>
      {data.groups.map((g) => (
        <div className="line" key={g.id}>
          {g.name}
          <button
            onClick={() =>
              confirm("Remove this group from all players?") &&
              save({ kind: "remove_group", ...g })
            }
          >
            Remove
          </button>
        </div>
      ))}
    </>
  );
}
export function PlayerForm({
  data: d,
  player: p,
  save,
}: {
  data: State;
  player: Player;
  save: Save;
}) {
  const genders = ["Male", "Female"];
  const roles = new Set([
    p.role,
    "member",
    "suspended",
    ...(d.owner ? ["admin"] : []),
  ]);
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const f = new FormData(e.currentTarget);
        const role = f.get("role") || p.role;
        const aliases = f
          .get("aliases")
          ?.toString()
          .split("\n")
          .map((alias) => alias.trim())
          .filter(Boolean);
        if (
          role === "admin" &&
          p.role !== "admin" &&
          !confirm("Grant admin privileges?")
        )
          return;
        save({
          kind: "player",
          id: p.id,
          version: p.version,
          name: f.get("name"),
          gender: f.get("gender"),
          ...(aliases && { aliases }),
          active: f.has("active"),
          role,
          groups: f.getAll("groups").map(Number),
        });
      }}
    >
      <h2>Player #{p.id}</h2>
      <p>Telegram ID · {p.telegram_id}</p>
      <label>
        Display name
        <input required name="name" defaultValue={p.name} maxLength={60} />
      </label>
      <label>
        Gender
        <select name="gender" defaultValue={p.gender}>
          {!genders.includes(p.gender) && (
            <option value={p.gender}>{p.gender} (current)</option>
          )}
          {genders.map((gender) => (
            <option key={gender}>{gender}</option>
          ))}
        </select>
      </label>
      {p.aliases && (
        <label>
          Aliases (up to five, one per line)
          <textarea
            name="aliases"
            rows={3}
            defaultValue={p.aliases.join("\n")}
          />
        </label>
      )}
      <label>
        Access
        <select
          name="role"
          defaultValue={p.role}
          disabled={p.role === "admin" && (!d.owner || p.id === d.me)}
        >
          {[...roles].map((r) => (
            <option key={r} value={r}>
              {r === "member" ? "Approved member" : r}
            </option>
          ))}
        </select>
      </label>
      <label>
        <input type="checkbox" name="active" defaultChecked={!!p.active} />{" "}
        Active player
      </label>
      <h3>Groups</h3>
      {d.groups.map((g) => (
        <label key={g.id}>
          <input
            type="checkbox"
            name="groups"
            value={g.id}
            defaultChecked={p.groups.includes(g.id)}
          />{" "}
          {g.name}
        </label>
      ))}
      <button className="primary">Save player</button>
    </form>
  );
}
