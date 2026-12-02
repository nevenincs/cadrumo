// Deterministic terminal sessions for the scenario host. They feed the real
// xterm view the same event sequence a host session would: `started`, `data`
// frames, then `exited`. Nothing runs behind them, and every reply says so.

import type {
  TerminalEvent,
  TerminalKind,
  TerminalSession,
} from "../../shell/host";
const encoder = new TextEncoder();
const decoder = new TextDecoder();

const ESC = "\x1b";
const RESET = `${ESC}[0m`;
const DIM = `${ESC}[2m`;

type Size = { cols: number; rows: number };

type Program = {
  start(): void;
  input(text: string): void;
  resize(size: Size): void;
};

type Io = {
  write(text: string): void;
  exit(code: number): void;
};

/** Drops escape sequences (arrow keys, function keys, bracketed paste marks):
 * they are not text for a line. A CSI sequence runs to its final byte, any
 * other escape takes one character. */
function withoutControlSequences(text: string): string {
  let plain = "";
  for (let at = 0; at < text.length; at++) {
    if (text[at] !== ESC) {
      plain += text[at];
      continue;
    }
    at++;
    // An SS3 sequence (application-mode function and arrow keys) takes one
    // more character after its introducer.
    if (text[at] === "O") at++;
    if (text[at] !== "[") continue;
    // A CSI sequence ends at its final byte, "@" through "~".
    let code: number;
    do code = text.charCodeAt(++at);
    while (at < text.length && (code < 0x40 || code > 0x7e));
  }
  return plain;
}

/** A prompt with line editing: enough to type, correct and submit a line. */
function lineShell(
  io: Io,
  options: {
    banner: string;
    prompt: string;
    exits: readonly string[];
    reply: (line: string) => string;
  },
): Program {
  let line = "";
  const prompt = () => io.write(options.prompt);
  return {
    start() {
      io.write(options.banner);
      prompt();
    },
    input(text) {
      for (const char of withoutControlSequences(text)) {
        if (char === "\r" || char === "\n") {
          io.write("\r\n");
          const entered = line.trim();
          line = "";
          if (options.exits.includes(entered)) return io.exit(0);
          if (entered) io.write(`${DIM}${options.reply(entered)}${RESET}\r\n`);
          prompt();
        } else if (char === "\x7f" || char === "\b") {
          if (!line) continue;
          // By code point, so a character outside the basic plane goes whole.
          line = [...line].slice(0, -1).join("");
          io.write("\b \b");
        } else if (char === "\x03") {
          line = "";
          io.write("^C\r\n");
          prompt();
        } else if (char >= " ") {
          line += char;
          io.write(char);
        }
      }
    },
    resize() {},
  };
}

function program(kind: TerminalKind, io: Io): Program {
  if (kind === "python")
    return lineShell(io, {
      banner: `CADRUMO (simulated), Python [development scenario]\r\n${DIM}Nothing evaluates here. exit() ends the session.${RESET}\r\n`,
      prompt: ">>> ",
      exits: ["exit()", "quit()"],
      reply: () => "simulated session: nothing was evaluated",
    });
  return lineShell(io, {
    banner: `${DIM}Simulated console. No shell is running. exit ends the session.${RESET}\r\n`,
    prompt: "PS C:\\Users\\demo> ",
    exits: ["exit"],
    reply: (line) => `simulated session: "${line}" was not run`,
  });
}

/**
 * Opens a fixture session. `silent` starts and prints nothing, which is what
 * an idle or just-started child looks like.
 */
export function openFixtureTerminal(
  kind: TerminalKind,
  listener: (event: TerminalEvent) => void,
  mode: "fixture" | "silent" | "failing",
): TerminalSession {
  let open = true;
  const io: Io = {
    write(text) {
      if (!open) return;
      listener({
        type: "data",
        bytes: encoder.encode(text),
        drawn: () => undefined,
      });
    },
    exit(code) {
      if (!open) return;
      open = false;
      listener({ type: "exited", code });
    },
  };
  const running = mode === "fixture" ? program(kind, io) : null;
  // After the open call resolves, as a host session's first frame usually is.
  window.setTimeout(() => {
    if (!open) return;
    listener({ type: "started" });
    running?.start();
    if (mode !== "failing") return;
    // A failure mid-session: output, then the failure, then the exit, in the
    // order the host reports a read failure.
    io.write("Simulated session: output before a failure.\r\n");
    listener({ type: "failed", message: "read_failed" });
    io.exit(1);
  }, 0);
  return {
    write(bytes) {
      if (open) running?.input(decoder.decode(bytes));
      return Promise.resolve();
    },
    resize(cols, rows) {
      if (open) running?.resize({ cols, rows });
      return Promise.resolve();
    },
    close() {
      open = false;
      return Promise.resolve();
    },
  };
}
