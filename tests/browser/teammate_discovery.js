const assert = require("node:assert/strict");
const { setTimeout: delay } = require("node:timers/promises");
const { createInterface } = require("node:readline");
const checkEditor = require("./teammate_editor_checks.js");
const checkParticipation = require("./teammate_participation_checks.js");
const checkIntegration = require("./teammate_integration_checks.js");
const checkInnovation = require("./teammate_innovation_checks.js");
const checkModeration = require("./teammate_moderation_checks.js");
const checkPresentation = require("./teammate_presentation_checks.js");
const checkUsability = require("./teammate_ux_checks.js");

const input = createInterface({ input: process.stdin });
const send = message => process.stdout.write(JSON.stringify(message) + "\n");

input.once("line", line => main(JSON.parse(line)).catch(error => {
    console.error(error.message);
    process.exitCode = 1;
}).finally(() => {
    input.close();
    process.stdin.destroy();
}));

async function main({ origin, accounts, password }) {
    const calls = new Map();
    const responses = [];
    const exceptions = [];
    let id = 0;
    let failedRequest;
    let warnings = 0;
    let discard = false;
    async function call(method, params = {}) {
        const requestId = ++id;
        return new Promise((resolve, reject) => {
            const timeout = setTimeout(() => {
                calls.delete(requestId);
                reject(Error("Timed out waiting for " + method));
            }, 12000);
            calls.set(requestId, {
                resolve: result => { clearTimeout(timeout); resolve(result); },
                reject: error => { clearTimeout(timeout); reject(error); },
            });
            send({ id: requestId, method, params });
        });
    }
    input.on("line", line => {
        const message = JSON.parse(line);
        if (message.id) {
            const handlers = calls.get(message.id);
            calls.delete(message.id);
            if (!handlers) return;
            if (message.error) handlers.reject(Error(message.error.message));
            else handlers.resolve(message.result);
        }
        if (message.method === "Network.responseReceived") {
            const response = message.params.response;
            if (response.url.startsWith(origin + "/")) responses.push([response.url, response.status]);
        }
        if (message.method === "Runtime.exceptionThrown") exceptions.push(message.params.exceptionDetails.text);
        if (message.method === "Page.javascriptDialogOpening" && message.params.type === "beforeunload") {
            warnings++;
            call("Page.handleJavaScriptDialog", { accept: discard }).catch(error => exceptions.push(error.message));
            discard = false;
        }
        if (message.method === "Fetch.requestPaused") {
            const { requestId, request } = message.params;
            const fail = failedRequest && request.url.includes(failedRequest);
            if (fail) failedRequest = undefined;
            call(fail ? "Fetch.failRequest" : "Fetch.continueRequest", {
                requestId, ...(fail ? { errorReason: "InternetDisconnected" } : {}),
            }).catch(error => exceptions.push(error.message));
        }
    });

    async function evaluate(expression) {
        const reply = await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture: true });
        if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception?.description || expression);
        return reply.result.value;
    }
    async function until(expression) {
        const deadline = Date.now() + 10000;
        while (Date.now() < deadline) {
            if (await evaluate(expression)) return;
            await delay(50);
        }
        throw Error("Missing " + expression + " at " + await evaluate("location.pathname + location.search"));
    }
    async function navigate(path, expected = 200) {
        const before = responses.length;
        await call("Page.navigate", { url: origin + path });
        await until(`location.pathname === ${JSON.stringify(path.split("?")[0])} && document.readyState === 'complete'`);
        assert.ok(responses.slice(before).some(([url, status]) => url === origin + path && status === expected), path);
    }
    const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
    const submit = text => evaluate(`document.querySelector('#id_q').value = ${JSON.stringify(text)}; document.querySelector('[data-team-filters]').requestSubmit(); true`);
    const heading = text => until(`document.body?.innerText.includes(${JSON.stringify(text)})`);
    const pass = label => send({ progress: "PASS H.3 " + label });
    async function signIn(alias, destination) {
        await call("Network.clearBrowserCookies");
        await navigate("/login/?next=" + destination);
        await evaluate(`document.querySelector('#username').value = ${JSON.stringify(accounts[alias])};
            document.querySelector('#password').value = ${JSON.stringify(password)}; true`);
        await click("#loginButton");
        await until(`location.pathname === ${JSON.stringify(destination)} && document.readyState === 'complete'`);
    }

    await call("Page.enable");
    await call("Network.enable");
    await call("Runtime.enable");
    await navigate("/teammates/", 404);
    await navigate("/teammates/my-games/", 404);
    await signIn("Demo Observer", "/teammates/my-games/");
    await heading("There are no open demo listings for the games in your library yet.");
    send({ progress: "PASS H.10 observer library with no matching teams" });
    await signIn("Demo Player 01", "/teammates/");
    await heading("38 teams found");
    await until("Array.from(document.querySelectorAll('[data-team-art]')).some(image => image.naturalWidth > 0)");
    assert.ok(responses.some(([url, status]) => url.includes("/games-demo-assets/") && status === 200));
    pass("guest denial, synthetic sign-in, discovery and artwork");

    await call("Fetch.enable", { patterns: [{ urlPattern: origin + "/teammates/*", resourceType: "Fetch" }] });
    await checkUsability({
        call, evaluate, until, navigate, click, heading, signIn, responses, origin,
        failNext: path => { failedRequest = path; }, progress: message => send({ progress: message }),
    });
    await submit("Moon Circuit");
    await until("document.body.innerText.includes('1 team found') && location.search.includes('Moon+Circuit')");
    await heading("Crater Line Crew");
    await evaluate("history.back()");
    await until("location.search === '' && document.body.innerText.includes('38 teams found')");
    await evaluate("history.forward()");
    await until("location.search.includes('Moon+Circuit') && document.body.innerText.includes('1 team found')");
    pass("AJAX pagination, search, URLs and Back/Forward");

    failedRequest = "q=Star+Foundry";
    await submit("Star Foundry");
    await until("!document.querySelector('[data-team-error]').hidden");
    await heading("Check your connection and try again");
    await click("[data-team-retry]");
    await until("location.search.includes('Star+Foundry') && document.body.innerText.includes('2 teams found')");
    await evaluate("document.querySelector('#id_q').value='Cloud'; document.querySelector('form[data-team-filters]').requestSubmit(); " +
                   "document.querySelector('#id_q').value='Orbital'; document.querySelector('form[data-team-filters]').requestSubmit(); true");
    await until("location.search.includes('Orbital') && document.body.innerText.includes('Docking Practice')");
    assert.equal(await evaluate("document.body.innerText.includes('The Sky Gardeners')"), false);
    await heading("All places taken");
    pass("network error, retry, rapid requests and full team");

    await navigate("/teammates/my-games/");
    await heading("From your GameHub library");
    await heading("10 teams found");
    await click("[data-role-finder] summary");
    await evaluate("const search = document.querySelector('[data-role-search]'); search.value='Builder'; search.dispatchEvent(new Event('input',{bubbles:true})); true");
    await click("[data-role-results] [data-pick-role='builder']");
    assert.equal(await evaluate("document.querySelector('#id_role').value"), "builder");
    await until("location.search.includes('role=builder') && document.body.innerText.includes('2 teams found')");
    await click(".teammates-card-link");
    await heading("Places on this team");
    assert.ok(responses.some(([url, status]) => /\/teammates\/\d+\/$/.test(url) && status === 200));
    pass("library grouping, searchable roles and team details");

    await navigate("/teammates/");
    for (const [width, height] of [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]]) {
        await call("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
        await until(`innerWidth === ${width}`);
        const layout = await evaluate(`(() => {
            const cards = [...document.querySelectorAll('.teammates-card')].map(card => card.getBoundingClientRect());
            return {
                documentWidth: document.documentElement.scrollWidth,
                cardCount: cards.length,
                outside: cards.filter(rect => rect.left < 0 || rect.right > innerWidth).length,
                overlaps: !cards.every((rect, first) => cards.slice(first + 1).every(other =>
                    rect.right <= other.left || other.right <= rect.left || rect.bottom <= other.top || other.bottom <= rect.top)),
                overflow: [...document.body.querySelectorAll('*')].map(element => [
                    element.id || element.className || element.tagName, Math.round(element.getBoundingClientRect().right),
                ]).filter(([, right]) => right > innerWidth).slice(0, 8),
            };
        })()`);
        assert.ok(layout.documentWidth <= width && layout.cardCount === 12 && !layout.outside && !layout.overlaps,
                  `${width} x ${height}: ${JSON.stringify(layout)}`);
    }
    await evaluate("document.querySelector('#id_q').focus()");
    await call("Input.dispatchKeyEvent", { type: "keyDown", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
    await call("Input.dispatchKeyEvent", { type: "keyUp", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
    await until("document.activeElement.id === 'id_mode' && document.activeElement.matches(':focus-visible')");
    assert.deepEqual(exceptions, []);
    pass("five desktop sizes, keyboard focus and clean JavaScript console");
    await checkEditor({ call, evaluate, until, navigate, click, heading, warnings: () => warnings,
        discardNext: () => { discard = true; },
        progress: message => send({ progress: message }) });
    await checkInnovation({ call, evaluate, until, navigate, click, heading, progress: message => send({ progress: message }) });
    await checkParticipation({ evaluate, until, navigate, click, heading, signIn, progress: message => send({ progress: message }) });
    await checkIntegration({
        call, evaluate, until, navigate, click, heading, submit,
        failNext: path => { failedRequest = path; },
        progress: message => send({ progress: message }),
    });
    await checkModeration({
        call, evaluate, until, navigate, click, heading, submit, signIn, progress: message => send({ progress: message }),
    });
    await checkPresentation({
        call, evaluate, until, navigate, click, heading, submit, signIn, progress: message => send({ progress: message }),
    });
    assert.deepEqual(exceptions, []);
    send({ id: ++id, method: "Browser.close" });
}
