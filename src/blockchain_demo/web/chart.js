// How the difficulty follows the speed of the miners: two small charts over the same blocks.

import { duration, figure, h, number, s } from "/dom.js";

const HEIGHT = 130;
const LEFT = 64;
const RIGHT = 12;
const TOP = 12;
const BOTTOM = 22;

// The drawing is narrower on a phone, so that its letters are not scaled down with it.
const narrow = window.matchMedia("(max-width: 40rem)");

/** Draw the block times against the goal, and the difficulty that reacts to them. */
export function drawPace(blocks, goal) {
  // The genesis time is a constant, so the first gap means nothing.
  const pairs = blocks.slice(1).filter(({ header }) => header.height > 1);
  if (pairs.length < 2) return [];
  const times = pairs.map(({ header }) => {
    const before = blocks[header.height - blocks[0].header.height - 1].header;
    return { height: header.height, value: (header.timestamp - before.timestamp) / 1000 };
  });
  const work = pairs.map(({ header }) => ({ height: header.height, value: header.difficulty }));
  // One long pause must not flatten everything else, so the axis ends at a few times what is usual.
  const usual = times.map(({ value }) => value).sort((a, b) => a - b)[times.length >> 1];
  const ceiling = 4 * Math.max(goal / 1000, usual);
  const clipped = times.some(({ value }) => value > ceiling);
  const readout = h("p", { class: "readout", "aria-live": "off" });
  const rest = `Block ${number(times[0].height)} to ${number(times.at(-1).height)}. Point at a block to read its values.`;
  readout.textContent = rest;

  function inspect(index) {
    readout.textContent =
      index === null
        ? rest
        : `Block ${number(times[index].height)}: ${duration(times[index].value)} after the block before, ` +
          `difficulty ${number(work[index].value)}.`;
  }

  return h(
    "section",
    null,
    h("h2", null, "The network keeps its pace"),
    figure(
      2,
      h(
        "div",
        null,
        h("h3", { class: "chart-title" }, "Seconds since the block before"),
        drawPanel(times, {
          goal: goal / 1000,
          ceiling,
          unit: (value) => duration(value),
          dots: true,
          inspect,
        }),
        h("h3", { class: "chart-title" }, "Difficulty, in expected hashes"),
        drawPanel(work, { unit: compact, inspect }),
        readout,
      ),
      `The goal is one block every ${duration(goal / 1000)} (the dashed line). When blocks come too fast the difficulty rises, ` +
        "when they come too slowly it falls, at most by a factor of 4 each time. More miners do not make more blocks, " +
        "only more difficult ones." +
        (clipped ? " A triangle marks a pause too long for the chart." : ""),
    ),
  );
}

function compact(value) {
  return value.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 });
}

function drawPanel(points, { goal, ceiling = Infinity, unit, dots = false, inspect }) {
  const width = narrow.matches ? 340 : 720;
  const highest = Math.max(goal ?? 0, ...points.map(({ value }) => value));
  const top = Math.min(highest, ceiling) * 1.08 || 1;
  const step = (width - LEFT - RIGHT) / points.length;
  const x = (index) => LEFT + (index + 0.5) * step;
  const y = (value) => TOP + (1 - value / top) * (HEIGHT - TOP - BOTTOM);
  const marker = s("line", { class: "cursor", y1: TOP, y2: HEIGHT - BOTTOM, visibility: "hidden" });

  function move(index) {
    inspect(index);
    marker.setAttribute("visibility", index === null ? "hidden" : "visible");
    if (index === null) return;
    marker.setAttribute("x1", x(index));
    marker.setAttribute("x2", x(index));
  }

  const stairs = points
    .map(
      ({ value }, i) => `${i === 0 ? "M" : "L"}${x(i) - step / 2} ${y(value)}H${x(i) + step / 2}`,
    )
    .join("");
  const every = Math.ceil(points.length / (narrow.matches ? 5 : 8));
  const size = points.length > 60 ? 2.5 : narrow.matches ? 3 : 4;
  return s(
    "svg",
    {
      class: "chart",
      viewBox: `0 0 ${width} ${HEIGHT}`,
      role: "img",
      "aria-label": `From ${unit(points[0].value)} to ${unit(points.at(-1).value)}`,
      on: {
        pointermove(event) {
          const box = event.currentTarget.getBoundingClientRect();
          const position = ((event.clientX - box.left) / box.width) * width;
          move(Math.min(points.length - 1, Math.max(0, Math.floor((position - LEFT) / step))));
        },
        pointerleave: () => move(null),
      },
    },
    [0, top / 1.08].map((value) => [
      s("line", { class: "grid", x1: LEFT, x2: width - RIGHT, y1: y(value), y2: y(value) }),
      s(
        "text",
        { x: LEFT - 8, y: y(value) + 4, "text-anchor": "end" },
        value === 0 ? "0" : unit(value),
      ),
    ]),
    points.map(({ height }, i) =>
      i % every === 0
        ? s("text", { x: x(i), y: HEIGHT - 5, "text-anchor": "middle" }, String(height))
        : null,
    ),
    goal !== undefined &&
      s("line", { class: "goal", x1: LEFT, x2: width - RIGHT, y1: y(goal), y2: y(goal) }),
    marker,
    dots
      ? points.map(({ value }, i) =>
          value > ceiling
            ? s("path", { class: "beyond", d: `M${x(i)} 2l5 9h-10z` })
            : s("circle", { cx: x(i), cy: y(value), r: size }),
        )
      : s("path", { class: "line", d: stairs }),
  );
}
