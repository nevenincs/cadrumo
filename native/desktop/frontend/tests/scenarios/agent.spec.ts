import { expect, test, type Locator, type Page } from "@playwright/test";
import { catalogsUnderEngine } from "../../src/dev/fixtures/agentCatalog";
import {
  agentColumn as column,
  agentTurns,
  approvalPrompt,
  ask,
  conversation,
  live,
  matrixCell,
  matrixLane,
  matrixRows,
  messageField as field,
  openConversation,
  openHistory,
  personTurns,
  pickWay,
  refusalOfSend,
  replyFacts,
  replyState,
  scenarioOnly,
  send,
  settled,
  toolRow,
  toolRows,
  worded,
} from "../support/agent";
import { SERVED_ENGINE } from "../support/servedLocalLanes";
import { label } from "../support/strings";

// The agent column at work: a message goes when the person sends it, its
// reply streams into the conversation as the host writes it, a reply can be
// stopped, and what can run it is the agent's own catalog. The scenario
// host's reply repeats the message; its stream sends one frame twice, or with
// `stream=gap` loses the stream once.
//
// These specs also run against the desktop and the real agent. Whatever only
// the scenario host can answer, such as its call log, the words of its replies
// or a message it answers in a way of its own, is left to it.

const open = (target: Page, scenario = "signed-in", query = "") =>
  target.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off${query}`);

const calls = (target: Page) =>
  target.evaluate(() => window.__scenarioHostCalls ?? []);

/** The reply the scenario host writes to `text`, as one message: what it says
 * before the tool and what it says after, a paragraph apart. */
const replyTo = (text: string) =>
  `Lo miro en tus apuntes. Has escrito: «${text}». En estos datos de prueba no hay nada que revisar.`;

const accountMenuButton = (target: Page) =>
  target.getByRole("button", {
    name: label("desktop.titlebar.profile_menu"),
  });
const accountMenu = (target: Page) => target.locator(".account-menu");

test.beforeEach(async ({ page: target }) => {
  await target.addInitScript(() => {
    if (sessionStorage.getItem("layout-cleared")) return;
    localStorage.clear();
    sessionStorage.setItem("layout-cleared", "1");
  });
});

/** A label as a literal pattern, for one with numbers left open. */
const escapedPattern = (text: string) =>
  text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

test("a ready runtime is observed again after the profile is locked and unlocked", async ({
  page: target,
}) => {
  scenarioOnly("The scenario host controls these status and catalog reads.");
  await open(target);
  await expect
    .poll(
      async () =>
        (await calls(target)).filter(
          (call) => call === "agentProviderCatalogResolved",
        ).length,
    )
    .toBe(1);
  expect(
    (await calls(target)).filter((call) => call === "agentProviderCatalog"),
  ).toHaveLength(1);

  // The status the unlocked profile asks for waits on the host until the
  // check below has run; the ready one from before sign-out is the only
  // ready the window has heard.
  await target.evaluate(() => window.__scenarioAgentStatusHold?.hold());
  await accountMenuButton(target).click();
  await accountMenu(target)
    .getByRole("menuitem", {
      name: label("desktop.account.sign_out"),
      exact: true,
    })
    .click();
  await accountMenu(target)
    .getByRole("menuitem", {
      name: label("desktop.signin.submit"),
      exact: true,
    })
    .click();
  await expect(target.locator("#profile-password")).toBeFocused();
  await target.locator("#profile-password").fill("anything");
  await target
    .locator(".sign-in")
    .getByRole("button", {
      name: label("desktop.signin.submit"),
      exact: true,
    })
    .click();

  await expect
    .poll(
      async () =>
        (await calls(target)).filter((call) => call === "agentStatusHeld")
          .length,
    )
    .toBeGreaterThanOrEqual(1);
  // The new read is still waiting on the host. A ready value from before
  // sign-out must not trigger a catalog read for the newly unlocked profile.
  expect(
    (await calls(target)).filter((call) => call === "agentProviderCatalog"),
  ).toHaveLength(1);
  await target.evaluate(() => window.__scenarioAgentStatusHold?.release());
  await expect
    .poll(
      async () =>
        (await calls(target)).filter((call) => call === "agentStatusResolved")
          .length,
    )
    .toBeGreaterThan(1);
  await expect
    .poll(
      async () =>
        (await calls(target)).filter((call) => call === "agentProviderCatalog")
          .length,
    )
    .toBe(2);
});

test("a message goes when it is sent, and its reply streams in once", async ({
  page: target,
}) => {
  await open(target);
  // The development lane says so for as long as it is used.
  await expect(column(target).getByRole("note")).toHaveText(
    label("desktop.agent.lane_notice"),
  );
  // Sending is the person's decision: nothing asks them to confirm it.
  await ask(target, "¿Cuánto IVA pagué en julio?");
  const log = conversation(target);
  await expect(log).toContainText("¿Cuánto IVA pagué en julio?");
  await settled(target);
  await expect(personTurns(target)).toHaveCount(1);
  await expect(agentTurns(target)).toHaveCount(1);
  await expect(log).not.toContainText(label("desktop.agent.working"));
  await expect(
    column(target).getByRole("region", {
      name: worded("desktop.agent.consent_title"),
    }),
  ).toHaveCount(0);

  if (live()) return;
  // The reply is one message, whole: the frame sent twice is applied once, and
  // the tool between its two parts does not start another message.
  await expect(agentTurns(target)).toHaveText([
    replyTo("¿Cuánto IVA pagué en julio?"),
  ]);
  // The tool is named as the agent names it, with its kind and where it got to.
  const row = toolRow(target, "ledger_list");
  await expect(row).toHaveCount(1);
  await expect(row).toContainText(label("desktop.agent.tool_kind_read"));
  await expect(row).toContainText(label("desktop.agent.tool_done"));
  // The conversation is named after its first message once the reply ends.
  await expect(
    column(target).getByRole("heading", {
      name: "¿Cuánto IVA pagué en julio?",
    }),
  ).toBeVisible();
  // What the agent served of the reply: what it ran with and its tokens.
  await expect(replyFacts(target)).toHaveText([
    "Ran with: Example Alpha, Fixture Deep",
    new RegExp(
      `^${escapedPattern(label("desktop.agent.usage", { input: "NUMBER", output: "NUMBER" })).replaceAll("NUMBER", "[\\d,]+")}$`,
    ),
  ]);

  // The conversation was watched before anything was sent to it, and read
  // when it opened and again when the reply ended.
  const made = await calls(target);
  const observed = made.findIndex((call) => call.startsWith("agentObserve "));
  const sent = made.findIndex((call) => call.startsWith("agentSend "));
  expect(observed).toBeGreaterThanOrEqual(0);
  expect(sent).toBeGreaterThan(observed);
  expect(made.filter((call) => call.startsWith("agentObserve "))).toHaveLength(
    1,
  );
  expect(made.filter((call) => call.startsWith("agentHistory "))).toHaveLength(
    2,
  );

  // The next message continues the conversation in a run of its own, and the
  // first message is not shown twice for it.
  await send(target, "¿Y en agosto?");
  await settled(target);
  await expect(personTurns(target)).toHaveCount(2);
  await expect(agentTurns(target)).toHaveText([
    replyTo("¿Cuánto IVA pagué en julio?"),
    replyTo("¿Y en agosto?"),
  ]);
  // Two messages, two sends, and no question in between.
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentSend ")),
  ).toHaveLength(2);
});

test("two identical messages are two messages", async ({ page: target }) => {
  scenarioOnly("the scenario host's replies are what lets each one finish");
  await open(target);
  await send(target, "Hola");
  await settled(target);
  await ask(target, "Hola");
  await expect(personTurns(target)).toHaveCount(2);
  await settled(target);
  // The history gives both one id; only their order tells them apart.
  await expect(personTurns(target)).toHaveText([/Hola/, /Hola/]);
  await expect(agentTurns(target)).toHaveCount(2);
});

test("a reply stopped while it is written says it is stopping, and then that it was stopped", async ({
  page: target,
}) => {
  await open(target);
  await ask(target, "Repasa el trimestre");
  const stop = column(target).getByRole("button", {
    name: label("desktop.agent.stop"),
  });
  await expect(stop).toBeVisible();
  await stop.click();
  if (!live())
    // The agent stops a run in two steps, and the column says so between them.
    await expect(replyState(target)).toHaveText(
      label("desktop.agent.reply_stopping"),
    );
  await expect(conversation(target)).toContainText(
    label("desktop.agent.stopped"),
  );
  await expect(replyState(target)).toHaveCount(0);
  await expect(
    column(target).getByRole("button", {
      name: label("desktop.agent.send"),
      exact: false,
    }),
  ).toBeVisible();
  if (!live())
    await expect(conversation(target)).not.toContainText(
      replyTo("Repasa el trimestre"),
    );
});

test("a lost stream is recovered by reading again and watching anew", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host loses the stream where `stream=gap` asks");
  await open(target, "signed-in", "&stream=gap");
  await ask(target, "Hola");
  // The text the lost stream missed comes back with the replay the new watch
  // is given, and the reply is whole.
  await expect(agentTurns(target)).toHaveText([replyTo("Hola")]);
  await settled(target);
  const made = (await calls(target)).filter((call) =>
    /^agent(Observe|History) /.test(call),
  );
  // Watched and read, then the loss: watched anew and read again, and read
  // once more when the reply ended.
  expect(made.map((call) => call.split(" ")[0])).toEqual([
    "agentObserve",
    "agentHistory",
    "agentObserve",
    "agentHistory",
    "agentHistory",
  ]);
});

test("a reply ended because the sign-in was ending keeps its text and says how to go on, and a message goes on", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host ends a reply early when it is asked to");
  await open(target);
  await send(target, "Revisa las facturas antes de cerrar la sesión.");
  const paused = agentTurns(target);
  await expect(paused).toHaveCount(1);
  await expect(paused).toContainText("He revisado las facturas de enero.");
  await expect(paused).toContainText(label("desktop.agent.reply_paused"));
  await expect(paused).not.toContainText(label("desktop.agent.reply_failed"));
  await expect(conversation(target)).not.toContainText(
    label("desktop.agent.working"),
  );
  // Nothing goes on by itself; the person's next message does.
  await send(target, "Sigue");
  await expect(agentTurns(target)).toHaveCount(2);
  await settled(target);
  await expect(agentTurns(target).last()).toContainText(replyTo("Sigue"));
  await expect(agentTurns(target).first()).toContainText(
    label("desktop.agent.reply_paused"),
  );
});

test("a tool that failed is shown as failed", async ({ page: target }) => {
  scenarioOnly("the scenario host fails a tool when it is asked to");
  await open(target);
  await send(target, "La herramienta falla, prueba otra cosa.");
  await settled(target);
  const row = toolRow(target, "ledger_list");
  await expect(row).toHaveCount(1);
  await expect(row).toContainText(label("desktop.agent.tool_failed"));
  await expect(row).toContainText(label("desktop.agent.tool_kind_read"));
  // The reply goes on, and the failure is not hidden by it.
  await expect(agentTurns(target)).toHaveCount(1);
  await expect(toolRows(target)).toHaveCount(1);
});

test("a run that failed before it wrote shows why, from the run, with no message of the agent's", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host fails a run when it is asked to");
  await open(target);
  await send(target, "Esto falla antes de escribir.");
  const failure = agentTurns(target);
  await expect(failure).toHaveCount(1);
  await expect(failure).toContainText(
    label("desktop.agent.condition_provider_overloaded"),
  );
  await expect(failure).not.toContainText("529 overloaded_error");
  await expect(toolRows(target)).toHaveCount(0);
  await expect(conversation(target)).not.toContainText(
    label("desktop.agent.working"),
  );
  // Reading the conversation again gives the same, from the history.
  await column(target)
    .getByRole("button", { name: label("desktop.agent.new_conversation") })
    .click();
  await openConversation(target, "Esto falla antes de escribir.");
  await expect(agentTurns(target)).toHaveCount(1);
  await expect(agentTurns(target)).toContainText(
    label("desktop.agent.condition_provider_overloaded"),
  );
});

test("a conversation from the host that failed before it wrote shows the same", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "Pago fraccionado del 130");
  await expect(personTurns(target)).toHaveCount(1);
  await expect(agentTurns(target)).toHaveCount(1);
  await expect(agentTurns(target)).toContainText(
    label("desktop.agent.condition_provider_overloaded"),
  );
  await expect(agentTurns(target)).not.toContainText("529 overloaded_error");
});

test("an unauthenticated reply opens provider settings without showing internal failure prose", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host returns a typed authentication failure");
  await open(target);
  await send(target, "El proveedor requiere iniciar sesión.");
  await settled(target);

  const failed = agentTurns(target);
  await expect(failed).toContainText(label("desktop.agent.lane_signed_out"));
  await expect(failed).not.toContainText("auth_required");
  await expect(conversation(target)).not.toContainText(
    label("desktop.agent.working"),
  );
  await expect(
    failed.getByRole("button", { name: label("desktop.agent.retry") }),
  ).toHaveCount(0);

  await failed
    .getByRole("button", { name: label("desktop.agent.settings") })
    .click();
  await expect(
    target
      .getByRole("dialog", { name: label("desktop.settings.title") })
      .getByRole("region", { name: label("desktop.providers.title") }),
  ).toBeVisible();
});

test("a run whose model does not fit says so in its own words", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host settles a run as model_does_not_fit");
  await open(target);
  await send(target, "Esta respuesta se queda sin memoria.");
  await settled(target);

  const failed = agentTurns(target);
  await expect(failed).toContainText(
    label("desktop.agent.condition_model_does_not_fit"),
  );
  await expect(failed).not.toContainText(label("desktop.agent.reply_failed"));
  await expect(failed).not.toContainText("context exceeds memory");
  await expect(
    failed.getByRole("button", { name: label("desktop.agent.settings") }),
  ).toHaveCount(0);
  await expect(conversation(target)).not.toContainText(
    label("desktop.agent.working"),
  );
});

test("an unexpected provider condition uses the generic localized failure", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host sends an unexpected provider condition");
  await open(target);
  await send(target, "La respuesta trae una condición desconocida.");
  await settled(target);

  const failed = agentTurns(target);
  await expect(failed).toContainText(label("desktop.agent.reply_failed"));
  await expect(failed).not.toContainText("permission_requests");
  await expect(failed).not.toContainText("unexpected_internal_condition");
  await expect(
    failed.getByRole("button", { name: label("desktop.agent.settings") }),
  ).toHaveCount(0);
  await expect(conversation(target)).not.toContainText(
    label("desktop.agent.working"),
  );
});

test("a run stopped before it wrote says it was stopped", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "Facturas de septiembre");
  await expect(agentTurns(target)).toHaveCount(1);
  await expect(agentTurns(target)).toContainText(
    label("desktop.agent.stopped"),
  );
});

test("a conversation of several runs shows each message once, the tools before the reply they belong to", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "IVA del tercer trimestre");
  // The second run was seeded with the first's messages under new ids; the
  // host leaves them out.
  await expect(personTurns(target)).toHaveCount(2);
  await expect(personTurns(target).first()).toContainText(
    "¿Me preparas el 303?",
  );
  await expect(personTurns(target).last()).toContainText(
    "¿Y qué parte del soportado es deducible?",
  );
  await expect(agentTurns(target)).toHaveCount(2);
  await expect(agentTurns(target).first()).toContainText(
    "He leído 42 apuntes del trimestre.",
  );
  // Each tool as the agent named it, and where it got to.
  const read = toolRow(target, "ledger_list");
  await expect(read).toContainText(label("desktop.agent.tool_done"));
  const register = toolRow(target, "ledger_register_invoice");
  await expect(register).toContainText(label("desktop.agent.tool_failed"));
  await expect(register).toContainText(label("desktop.agent.tool_kind_edit"));
  // The tools come before the first reply's message, after the person's.
  const order = await conversation(target)
    .getByRole("listitem")
    .evaluateAll((items) =>
      items.map((item) =>
        item.querySelector("article")
          ? (item.querySelector("article")?.getAttribute("aria-label") ?? "")
          : "tool",
      ),
    );
  expect(order).toEqual([
    label("desktop.agent.you_said"),
    "tool",
    "tool",
    label("desktop.agent.agent_replied"),
    label("desktop.agent.you_said"),
    label("desktop.agent.agent_replied"),
  ]);
  // What the replies ran with and the tokens they used, all of them counted.
  await expect(replyFacts(target)).toHaveText([
    "Ran with: Example Alpha, Fixture Deep, High",
    label("desktop.agent.usage", { input: "39,290", output: "1,950" }),
  ]);
});

test("a new conversation is held back, saying why, while the column is already on one", async ({
  page: target,
}) => {
  await open(target);
  const literal = (words: string) =>
    words.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const named = literal(label("desktop.agent.new_conversation"));
  const why = literal(label("desktop.agent.already_new"));
  // The header's button, whose name gains the reason while it is held back;
  // a history row of an untitled conversation starts with the same words.
  const start = column(target).getByRole("button", {
    name: new RegExp(`^${named}(\\W+${why})?$`),
  });
  // Nothing is open and no conversation is shown: a new one is what is there.
  await expect(start).toHaveAttribute("aria-disabled", "true");
  await expect(start).toHaveAccessibleName(new RegExp(why));
  const body = await openHistory(target);
  await expect(body.getByText("Pago fraccionado del 130")).toBeVisible();
  await expect(start).not.toHaveAttribute("aria-disabled");
  await start.click();
  await expect(body.getByText("Pago fraccionado del 130")).toHaveCount(0);
  await expect(start).toHaveAttribute("aria-disabled", "true");
});

test("a conversation the agent was given no title for keeps the new-conversation heading", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  await expect(
    body.getByText(label("desktop.agent.new_conversation"), { exact: true }),
  ).toHaveCount(1);
  await body
    .getByText(label("desktop.agent.new_conversation"), { exact: true })
    .click();
  await expect(
    column(target).getByRole("heading", {
      name: label("desktop.agent.new_conversation"),
    }),
  ).toBeVisible();
  await expect(personTurns(target)).toContainText("¿Cuándo vence el 303?");
});

test("a run that needs repair, or is being reconciled, says so and takes no message", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const send = column(target).getByRole("button", {
    name: label("desktop.agent.send"),
    exact: false,
  });
  await openConversation(target, "Una respuesta que se quedó a medias");
  await expect(replyState(target)).toHaveText(
    label("desktop.agent.reply_repair_needed"),
  );
  // The transcript draws neither Working nor Stopped for it, and the agent
  // takes no message while it is so.
  await expect(conversation(target)).not.toContainText(
    label("desktop.agent.working"),
  );
  await expect(send).toHaveAttribute("aria-disabled", "true");
  await openConversation(target, "Una respuesta que se está conciliando");
  await expect(replyState(target)).toHaveText(
    label("desktop.agent.reply_reconciling"),
  );
  await expect(send).toHaveAttribute("aria-disabled", "true");
});

test("messages queued behind a run are counted, and the run is still going", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "Una respuesta con un mensaje en cola");
  await expect(replyState(target)).toHaveText(
    label("desktop.agent.reply_queued", { count: 2 }),
  );
  await expect(conversation(target)).toContainText(
    label("desktop.agent.working"),
  );
  await expect(toolRow(target, "ledger_list")).toBeVisible();
  await expect(
    column(target).getByRole("button", { name: label("desktop.agent.stop") }),
  ).toBeVisible();
});

test("a message sent while a reply is going is refused, and the column says a reply is in progress", async ({
  page: target,
}) => {
  scenarioOnly("the scenario host answers a message that says it is busy");
  await open(target);
  // Another client has a run going: the host refuses the send, and nothing is
  // queued.
  await ask(target, "Estoy ocupado, ¿puedes responder?");
  await expect(column(target).getByRole("alert")).toHaveText(
    label("desktop.agent.reply_in_progress"),
  );
  // The message is given back to be sent again.
  await expect(field(target)).toHaveValue("Estoy ocupado, ¿puedes responder?");
  await expect(personTurns(target)).toHaveCount(0);
  await expect(agentTurns(target)).toHaveCount(0);
});

test("a reply that is waiting on the person takes no second message", async ({
  page: target,
}) => {
  scenarioOnly("the session is reached through the scenario host");
  await open(target, "signed-in", "&asks=approval");
  await send(target, "Lee mis apuntes del trimestre.");
  await expect(approvalPrompt(target)).toBeVisible();
  // The column would not offer it; the host refuses it all the same.
  expect(await refusalOfSend(target, "Otra cosa más")).toBe(
    "agent_reply_in_progress",
  );
  await expect(approvalPrompt(target)).toBeVisible();
  await expect(personTurns(target)).toHaveCount(1);
});

test("a message is held at the agent's limit of 65536 characters", async ({
  page: target,
}) => {
  scenarioOnly("sending needs the scenario host's catalog to be ready");
  await open(target);
  const sendButton = column(target).getByRole("button", {
    name: label("desktop.agent.send"),
    exact: true,
  });
  await field(target).fill("a".repeat(65536));
  await expect(sendButton).not.toHaveAttribute("aria-disabled", "true");
  // Characters are code points: an emoji is one.
  await field(target).fill("😀".repeat(65536));
  await expect(sendButton).not.toHaveAttribute("aria-disabled", "true");
  await field(target).fill("a".repeat(65537));
  await expect(
    column(target).getByRole("button", {
      name: `${label("desktop.agent.send")}, ${label("desktop.agent.send_too_long", { count: 65537, max: 65536 })}`,
    }),
  ).toHaveAttribute("aria-disabled", "true");
  await field(target).press("Enter");
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentSend ")),
  ).toHaveLength(0);
});

test("a host without document storage keeps the documents door unavailable", async ({
  page: target,
}) => {
  scenarioOnly("This host deliberately offers no document storage.");
  await open(target, "signed-in", "&documents=unavailable");
  const door = column(target)
    .getByRole("button", { name: label("desktop.agent.documents") })
    .first();
  await expect(door).toHaveAttribute("aria-disabled", "true");
  // A control that cannot act is not enabled for a click; the press is made
  // all the same, as a person makes it.
  await door.click({ force: true });
  // Nothing opens in its place: the conversation's own area stays.
  await expect(
    column(target).getByRole("button", {
      name: label("desktop.agent.close_documents"),
    }),
  ).toHaveCount(0);
  await expect(
    column(target).getByRole("heading", {
      name: label("desktop.agent.welcome_title"),
    }),
  ).toBeVisible();
  // No listing is fabricated where the host offers none.
  if (live()) return;
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentDocuments")),
  ).toEqual([]);
  await openConversation(target, "IVA del tercer trimestre");
  // A control that cannot act is not enabled for a click; the press is made
  // all the same, as a person makes it.
  await door.click({ force: true });
  await expect(door).toHaveAttribute("aria-disabled", "true");
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentDocuments")),
  ).toEqual([]);
});

const rowOf = (body: Locator, title: string) =>
  body.getByRole("listitem").filter({ hasText: title });

test("a conversation is archived from the history for good, and cannot be restored", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  const archived = (count: number) =>
    label("desktop.agent.archived_toggle", { count });
  await expect(body.getByRole("button", { name: archived(2) })).toBeVisible();
  await rowOf(body, "Facturas de septiembre")
    .getByRole("button", { name: label("desktop.agent.archive") })
    .click();
  await expect(body.getByText("Facturas de septiembre")).toHaveCount(0);
  await expect(body.getByRole("button", { name: archived(3) })).toBeVisible();
  await body.getByRole("button", { name: archived(3) }).click();
  await expect(body.getByText("Facturas de septiembre")).toBeVisible();
  // The agent has no way to unarchive a run.
  await expect(
    rowOf(body, "Facturas de septiembre").getByRole("button", {
      name: new RegExp(`^${label("desktop.agent.restore")}`),
    }),
  ).toHaveAttribute("aria-disabled", "true");
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentArchive ")),
  ).toEqual(["agentArchive c-facturas-septiembre"]);
});

const titleField = (target: Page) =>
  column(target).getByRole("textbox", {
    name: label("desktop.agent.rename_label"),
  });

test("deletion asks first, can be cancelled, and removes only the chosen conversation", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "Facturas de septiembre");
  const body = await openHistory(target);
  const row = rowOf(body, "Facturas de septiembre");
  await row
    .getByRole("button", { name: label("desktop.agent.delete"), exact: true })
    .click();
  await expect(row.getByRole("group")).toBeVisible();
  await row
    .getByRole("button", { name: label("desktop.agent.cancel"), exact: true })
    .click();
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentDelete ")),
  ).toEqual([]);
  await row
    .getByRole("button", { name: label("desktop.agent.delete"), exact: true })
    .click();
  await row
    .getByRole("group")
    .getByRole("button", { name: label("desktop.agent.delete"), exact: true })
    .click();
  await expect(row).toHaveCount(0);
  await expect(body.getByText("IVA del tercer trimestre")).toBeVisible();
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentDelete ")),
  ).toEqual(["agentDelete c-facturas-septiembre"]);
  // Reopening history cannot resurrect the removed conversation.
  await body.getByText("IVA del tercer trimestre", { exact: true }).click();
  await openHistory(target);
  await expect(rowOf(body, "Facturas de septiembre")).toHaveCount(0);
});

test("archived conversations can be deleted from their history", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  await rowOf(body, "Facturas de septiembre")
    .getByRole("button", { name: label("desktop.agent.archive"), exact: true })
    .click();
  await body
    .getByRole("button", {
      name: label("desktop.agent.archived_toggle", { count: 3 }),
    })
    .click();
  const row = rowOf(body, "Facturas de septiembre");
  await row
    .getByRole("button", { name: label("desktop.agent.delete"), exact: true })
    .click();
  await row
    .getByRole("group")
    .getByRole("button", { name: label("desktop.agent.delete"), exact: true })
    .click();
  await expect(row).toHaveCount(0);
  await body
    .getByRole("button", { name: label("desktop.agent.show_active") })
    .click();
  await expect(
    body.getByRole("button", {
      name: label("desktop.agent.archived_toggle", { count: 2 }),
    }),
  ).toBeVisible();
});

test("a conversation is renamed from its row's context menu", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  await rowOf(body, "Facturas de septiembre").click({ button: "right" });
  // F2 renames the focused row, as the test below presses it: the menu's
  // Rename shows it, and the items no key runs show none.
  const menu = target.getByRole("menu");
  await expect(
    menu
      .getByRole("menuitem", {
        name: label("desktop.agent.rename"),
        exact: true,
      })
      .locator("kbd"),
  ).toHaveText("F2");
  await expect(
    menu
      .getByRole("menuitem", {
        name: label("desktop.agent.archive"),
        exact: true,
      })
      .locator("kbd"),
  ).toHaveCount(0);
  await target
    .getByRole("menuitem", { name: label("desktop.agent.rename") })
    .click();
  await expect(titleField(target)).toHaveValue("Facturas de septiembre");
  await titleField(target).fill("  Facturas del tercer trimestre ");
  await target.keyboard.press("Enter");
  await expect(titleField(target)).toHaveCount(0);
  await expect(body.getByText("Facturas del tercer trimestre")).toBeVisible();
  await expect(body.getByText("Facturas de septiembre")).toHaveCount(0);
  // The keyboard is back on the row it renamed.
  await expect(
    rowOf(body, "Facturas del tercer trimestre").getByRole("button").first(),
  ).toBeFocused();
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentRename ")),
  ).toEqual(["agentRename c-facturas-septiembre"]);
});

test("a rename F2 opened is given up with Escape, or with nothing changed", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  const row = rowOf(body, "Facturas de septiembre");
  await row.getByRole("button").first().focus();
  await target.keyboard.press("F2");
  await titleField(target).fill("Otro título");
  await target.keyboard.press("Escape");
  await expect(titleField(target)).toHaveCount(0);
  // Escape gives up the rename, and leaves the history open.
  await expect(body.getByText("Facturas de septiembre")).toBeVisible();
  await expect(row.getByRole("button").first()).toBeFocused();
  await target.keyboard.press("F2");
  await titleField(target).fill("   ");
  await target.keyboard.press("Enter");
  await expect(body.getByText("Facturas de septiembre")).toBeVisible();
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentRename ")),
  ).toEqual([]);
});

test("a double click on the conversation's title renames it, and does not maximize", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "Facturas de septiembre");
  const heading = column(target).getByRole("heading", {
    name: "Facturas de septiembre",
  });
  const width = (await column(target).boundingBox())?.width;
  await heading.dblclick();
  await titleField(target).fill("Facturas de septiembre revisadas");
  await target.keyboard.press("Enter");
  await expect(
    column(target).getByRole("heading", {
      name: "Facturas de septiembre revisadas",
    }),
  ).toBeVisible();
  expect((await column(target).boundingBox())?.width).toBe(width);
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentRename ")),
  ).toEqual(["agentRename c-facturas-septiembre"]);
});

test("the conversation title's menu offers Rename with no key, since none renames from the title", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  await openConversation(target, "Facturas de septiembre");
  await column(target)
    .getByRole("heading", { name: "Facturas de septiembre" })
    .click({ button: "right" });
  const menu = target.getByRole("menu");
  const rename = menu.getByRole("menuitem", {
    name: label("desktop.agent.rename"),
    exact: true,
  });
  await expect(rename).toBeVisible();
  await expect(rename.locator("kbd")).toHaveCount(0);
  await target.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
});

test("a title the agent will not take is refused, and the history says why", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  await rowOf(body, "Facturas de septiembre").click({ button: "right" });
  await target
    .getByRole("menuitem", { name: label("desktop.agent.rename") })
    .click();
  // The field holds no more than the agent keeps; a control character is
  // the host's to refuse.
  await titleField(target).fill("Facturas\u0007");
  await target.keyboard.press("Enter");
  await expect(body.getByRole("alert")).toBeVisible();
  await expect(body.getByText("Facturas de septiembre")).toBeVisible();
});

test("a conversation with a reply going cannot be archived, and the history says why", async ({
  page: target,
}) => {
  scenarioOnly("the conversations are the scenario host's");
  await open(target);
  const body = await openHistory(target);
  await rowOf(body, "Una respuesta con un mensaje en cola")
    .getByRole("button", { name: label("desktop.agent.archive") })
    .click();
  await expect(body.getByRole("alert")).toHaveText(
    label("desktop.agent.reply_in_progress"),
  );
  await expect(
    body.getByText("Una respuesta con un mensaje en cola"),
  ).toBeVisible();
});

test("an agent that cannot serve says why, and nothing can be sent", async ({
  page: target,
}) => {
  scenarioOnly("only the scenario host can publish a service refusal");
  await open(target);
  await target.evaluate(() =>
    window.__scenarioAgentPublishStatus?.({
      state: "refused",
      code: "agent_signed_out",
      lane: "development",
    }),
  );
  await expect(column(target).getByRole("note")).toBeVisible();
  await expect(column(target).getByRole("status")).toContainText(
    label("desktop.agent.service_signed_out"),
  );
  await column(target)
    .getByRole("button", { name: label("desktop.agent.retry"), exact: true })
    .click();
  await expect.poll(() => calls(target)).toContain("agentRetry");
  await expect(column(target).getByRole("status")).toContainText(
    label("desktop.agent.service_signed_out"),
  );
  await field(target).fill("Hola");
  await expect(
    column(target).getByRole("button", {
      name: `${label("desktop.agent.send")}, ${label("desktop.agent.unavailable")}`,
    }),
  ).toBeVisible();
});

// What the fixture catalog holds under the default engine, read straight from
// it: the checks below compare the column with this, and none restates a
// provider.
const lanes = catalogsUnderEngine(SERVED_ENGINE).served.providers ?? [];
const nameOf = (id: string) =>
  lanes.find((lane) => lane.provider_id === id)?.display_name ?? id;

const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

const settingsButton = (target: Page) =>
  column(target).getByRole("button", {
    name: new RegExp(
      `^${escaped(label("desktop.agent.settings_label", { current: "" }))}`,
    ),
  });

/** Opens the model settings from the composer. */
async function openSettings(target: Page) {
  await settingsButton(target).first().click();
  return target.getByRole("dialog", {
    name: label("desktop.agent.settings_title"),
  });
}

/** The heading rows of every lane an open model matrix shows. */
const laneHeadings = (settings: Locator) =>
  settings.locator("tr[data-slot=model-matrix-lane]");

/** The columns of the cells the row of `model` on the lane `way` has, in
 * order: the provider's default, then each effort the model takes. */
const cellsOf = (settings: Locator, way: string, model: string) =>
  matrixRows(settings, way)
    .and(settings.locator(`[data-model="${model}"]`))
    .locator("[role=radio]")
    .evaluateAll((nodes) =>
      nodes.map((node) => node.getAttribute("data-column")),
    );

/** The name of the field the gateway lane's model is written in. */
const modelWrittenFor = `${label("desktop.agent.model")}, ${nameOf("zhipu")}`;

test("each catalog lane is one heading of the matrix with its provider's mark", async ({
  page: target,
}) => {
  scenarioOnly("the providers are the scenario host's catalog");
  await open(target);
  const settings = await openSettings(target);
  const headings = laneHeadings(settings);
  await expect(headings).toHaveCount(lanes.length);
  await expect(headings.locator("[data-slot=provider-mark]")).toHaveCount(
    lanes.length,
  );
  for (const lane of lanes) {
    const heading = matrixLane(
      settings,
      `${lane.provider_id}/${lane.transport}`,
    );
    await expect(heading).toContainText(lane.display_name);
    await expect(heading.locator("[data-slot=provider-mark]")).toHaveAttribute(
      "data-provider",
      lane.provider_id,
    );
    if (!lane.health.selectable)
      await expect(heading).toHaveAttribute("data-standing", "setup");
  }
  // Those that cannot run stay in the matrix, needing setup, with their
  // reason.
  await expect(
    settings.locator("tr[data-slot=model-matrix-lane][data-standing=setup]"),
  ).toHaveCount(lanes.filter((lane) => !lane.health.selectable).length);
  await expect(
    matrixLane(settings, "deepseek/cli").locator(
      "[data-slot=model-matrix-lane-words]",
    ),
  ).toHaveText(label("desktop.agent.lane_not_configured"));
});

test("a provider's separate catalog lanes each offer their own models", async ({
  page: target,
}) => {
  scenarioOnly("the providers are the scenario host's catalog");
  await open(target);
  const settings = await openSettings(target);
  await expect(settingsButton(target).first()).toHaveAccessibleName(
    new RegExp(escaped(nameOf("kimi"))),
  );
  await expect(
    matrixCell(settings, "kimi/api", "fixture-deep"),
  ).toHaveAttribute("aria-checked", "true");
  const held = matrixLane(settings, "kimi/cli");
  await expect(held).toHaveAttribute("data-standing", "setup");
  await expect(held).toContainText(label("desktop.agent.lane_signed_out"));
  // Example Beta runs both ways, with models of their own.
  await expect(
    matrixRows(settings, "qwen/api").getByRole("rowheader"),
  ).toHaveText(["Fixture Coder", "Fixture Chat"]);
  await expect(
    matrixRows(settings, "qwen/cli").getByRole("rowheader"),
  ).toHaveText(["Fixture Tiered", "Fixture Ultra"]);
  await pickWay(target, settings, "qwen/cli");
  // The composer names the provider and the model it is on.
  await expect(settingsButton(target).first()).toHaveAccessibleName(
    new RegExp(`${escaped(nameOf("qwen"))}, Fixture Ultra`),
  );
  await pickWay(target, settings, "zhipu/cli");
  // No choice but the matrix's own two filters stands beside its cells.
  await expect(settings.getByRole("radiogroup")).toHaveCount(2);
  await expect(
    settings.locator("[role=radiogroup]:not([data-filter-axis])"),
  ).toHaveCount(0);
});

test("the efforts offered follow the model chosen", async ({
  page: target,
}) => {
  scenarioOnly("the providers are the scenario host's catalog");
  await open(target);
  const settings = await openSettings(target);
  const composer = settingsButton(target).first();
  const words = (...keys: string[]) => keys.map((key) => label(key));
  // The columns are the provider's default and the efforts some shown model
  // takes, lowest first.
  await expect(settings.getByRole("columnheader")).toHaveText(
    words(
      "desktop.agent.model",
      "desktop.agent.effort_default",
      "desktop.agent.effort_low",
      "desktop.agent.effort_medium",
      "desktop.agent.effort_high",
      "desktop.agent.effort_xhigh",
      "desktop.agent.effort_max",
      "desktop.agent.effort_ultra",
    ),
  );
  // A model that takes every effort and names no default leaves the choice to
  // the provider, which is the cell chosen to start with.
  const deep = matrixCell(settings, "kimi/api", "fixture-deep");
  await expect(deep).toHaveAttribute("aria-checked", "true");
  await expect(deep).toHaveAccessibleName(
    label("desktop.agent.model_matrix_cell", {
      model: "Fixture Deep",
      effort: label("desktop.agent.effort_provider_default"),
    }),
  );
  expect(await cellsOf(settings, "kimi/api", "fixture-deep")).toEqual([
    "default",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
  ]);
  await matrixCell(settings, "kimi/api", "fixture-deep", "max").click();
  await expect(
    matrixCell(settings, "kimi/api", "fixture-deep", "max"),
  ).toHaveAttribute("aria-checked", "true");
  await expect(deep).toHaveAttribute("aria-checked", "false");
  await expect(composer).toContainText(
    `Fixture Deep · ${label("desktop.agent.effort_max")}`,
  );
  // Another model takes fewer, and its default is the one its catalog names.
  expect(await cellsOf(settings, "kimi/api", "fixture-quick")).toEqual([
    "default",
    "low",
    "medium",
  ]);
  await matrixCell(settings, "kimi/api", "fixture-quick").click();
  await expect(composer).toContainText(
    `Fixture Quick · ${label("desktop.agent.effort_medium")}`,
  );
  // One that takes none has no effort to choose.
  expect(await cellsOf(settings, "kimi/api", "fixture-plain")).toEqual([
    "default",
  ]);
  await matrixCell(settings, "kimi/api", "fixture-plain").click();
  await expect(composer).toHaveAccessibleName(/Fixture Plain$/);
  // Another provider's models take their own: Example Beta over its API takes none,
  // over its app it takes these.
  for (const model of ["fixture-coder", "fixture-chat"])
    expect(await cellsOf(settings, "qwen/api", model)).toEqual(["default"]);
  await pickWay(target, settings, "qwen/cli");
  await expect(
    matrixCell(settings, "qwen/cli", "fixture-ultra"),
  ).toHaveAttribute("aria-checked", "true");
  expect(await cellsOf(settings, "qwen/cli", "fixture-ultra")).toEqual([
    "default",
    "high",
    "ultra",
  ]);
  await expect(composer).toContainText(
    `Fixture Ultra · ${label("desktop.agent.effort_high")}`,
  );
  expect(await cellsOf(settings, "qwen/cli", "fixture-tiered")).toEqual([
    "default",
    "low",
    "medium",
    "high",
  ]);
  // Nothing was chosen on the last model, so this one applies its own
  // default, not the last one's.
  await matrixCell(settings, "qwen/cli", "fixture-tiered").click();
  await expect(composer).toContainText(
    `Fixture Tiered · ${label("desktop.agent.effort_medium")}`,
  );
  // A model's other settings are not offered: a run does not take them.
  await expect(settings.getByRole("combobox")).toHaveCount(0);
  await expect(settings).not.toContainText("Fixture service tier");
});

test("a provider that lists no models is given the model's id, and sends only with one", async ({
  page: target,
}) => {
  scenarioOnly("the providers are the scenario host's catalog");
  await open(target);
  const settings = await openSettings(target);
  await pickWay(target, settings, "zhipu/cli");
  // The lane's one row is the model written in it.
  await expect(matrixRows(settings, "zhipu/cli")).toHaveCount(1);
  const model = settings.getByRole("textbox", { name: modelWrittenFor });
  await expect(model).toHaveValue("");
  await expect(model).toHaveAttribute(
    "title",
    label("desktop.agent.model_written"),
  );
  // The efforts its row declares, and the provider's own.
  expect(await cellsOf(settings, "zhipu/cli", "")).toEqual(["default", "max"]);
  await target.keyboard.press("Escape");
  // No model, nothing to send.
  await field(target).fill("Hola");
  await expect(
    column(target).getByRole("button", {
      name: `${label("desktop.agent.send")}, ${label("desktop.agent.unavailable")}`,
    }),
  ).toBeVisible();
  const reopened = await openSettings(target);
  await reopened
    .getByRole("textbox", { name: modelWrittenFor })
    .fill("a-model-id");
  await target.keyboard.press("Escape");
  await expect(settingsButton(target).first()).toContainText("a-model-id");
  await field(target).press("Enter");
  await expect(conversation(target)).toContainText("Hola");
  expect(
    (await calls(target)).filter((call) => call.startsWith("agentSend ")),
  ).toHaveLength(1);
});
