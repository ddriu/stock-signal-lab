// Real Chromium acceptance with isolated Streamlit and SQLite. No production.
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {createRequire} from "node:module";
import {join} from "node:path";

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.SSL_PLAYWRIGHT_PATH || "playwright");
const root = process.env.SSL_RADAR_BROWSER_QA_DIR;
assert(root);
const base = process.env.SSL_RADAR_BROWSER_BASE || "http://127.0.0.1:8764";
const browser = await chromium.launch({executablePath: process.env.SSL_CHROME_PATH, headless: true,
    args: ["--disable-background-networking"]});

function sql(owner, query) {
    return execFileSync("sqlite3", ["-readonly", join(root, owner + ".sqlite"), query],
        {encoding: "utf8"}).trim();
}

function checkpoint() {
    return JSON.parse(sql("qa", "SELECT checkpoint FROM radar_review_checkpoints WHERE owner='qa'"));
}

async function open(owner, width, path="/radar") {
    const context = await browser.newContext({viewport: {width, height: 900}});
    await context.route(/^https?:\/\//, route =>
        route.request().url().startsWith(base) ? route.continue() : route.abort());
    const page = await context.newPage();
    await page.goto(base + path);
    await page.getByLabel("Usuario", {exact: true}).fill(owner);
    await page.getByLabel("Contraseña", {exact: true}).fill("local-radar-qa");
    await page.getByRole("button", {name: "Entrar", exact: true}).click();
    return {page, context};
}

const prices = page => page.getByRole("button", {name: "Actualizar precios", exact: true});
const analysis = page => page.getByRole("button", {name: "Actualizar análisis", exact: true});
const noException = async page => {
    assert.equal(await page.locator('[data-testid="stException"]').count(), 0);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2));
};

try {
    const desktop = await open("qa", 1360);
    await prices(desktop.page).waitFor();
    await noException(desktop.page);
    assert.equal(await prices(desktop.page).count(), 1);
    assert.equal(await analysis(desktop.page).count(), 1);
    const begun = performance.now();
    await prices(desktop.page).click();
    await desktop.page.getByText(/6\/180 con resultado registrado/).first().waitFor({timeout: 20000});
    const first = checkpoint();
    const confirmed = Object.keys(first.outcomes);
    assert.equal(confirmed.length, 6);
    assert.equal(first.mode, "prices");
    console.log("Browser 180: primer bloque confirmado en", Math.round(performance.now()-begun), "ms");
    await desktop.page.screenshot({path: join(root, "01-radar-progreso.png")});
    const pause = desktop.page.getByRole("button", {name: "Pausar revisión", exact: true});
    await pause.click();
    await desktop.page.getByText(/Revisión pausada por ti/).waitFor();
    assert.equal(checkpoint().paused, true);
    assert.equal(checkpoint().run_id, first.run_id);
    assert.deepEqual(Object.keys(checkpoint().outcomes).slice(0, 6), confirmed);
    await desktop.page.getByRole("button", {name: "Reanudar pendientes"}).waitFor({timeout: 15000});
    assert.equal(checkpoint().lease_until, null);
    await desktop.page.screenshot({path: join(root, "04-radar-pausa.png")});
    await desktop.context.close();

    const mobile = await open("qa", 390);
    await prices(mobile.page).waitFor();
    await noException(mobile.page);
    assert.equal(checkpoint().paused, true);
    assert.deepEqual(Object.keys(checkpoint().outcomes).slice(0, 6), confirmed);
    const resume = mobile.page.getByRole("button", {name: "Reanudar pendientes"});
    await resume.waitFor({timeout: 15000});
    await resume.press("Enter");
    await mobile.page.getByText(/180\/180 con resultado registrado/).waitFor({timeout: 105000});
    const finished = checkpoint();
    assert.equal(finished.run_id, first.run_id);
    assert.equal(Object.keys(finished.outcomes).length, 180);
    assert.equal(sql("qa", "SELECT count(*) FROM qa_provider_calls WHERE phase='fundamentals'"), "0");
    for (const ticker of confirmed) {
        assert.match(ticker, /^[\w.]+$/);
        assert.equal(sql("qa", `SELECT count(*) FROM qa_provider_calls WHERE ticker='${ticker}'`), "1");
    }
    await mobile.page.getByText("Ver qué ha faltado", {exact: true}).click();
    await mobile.page.getByText(/BROKEN: El proveedor no entregó/).waitFor();
    await mobile.page.screenshot({path: join(root, "02-radar-incidencias-movil.png")});
    console.log("Browser 180: cola completa, reanudada, primer bloque no repetido; total", Math.round(performance.now()-begun), "ms");

    await analysis(mobile.page).click();
    await mobile.page.getByText(/6\/180 con resultado registrado/).first().waitFor({timeout: 25000});
    await mobile.page.getByRole("link", {name: "Entradas hoy", exact: true}).click();
    await mobile.page.getByText("Técnico · días o semanas", {exact: true}).waitFor();
    await mobile.page.getByText("Crecimiento + momentum", {exact: true}).waitFor();
    await mobile.page.getByText("Largo plazo · tesis y valoración", {exact: true}).waitFor();
    await mobile.page.getByText(/entradas fuertes verificadas entre [1-9]\d* valores evaluados/).first().waitFor();
    await noException(mobile.page);
    await mobile.page.screenshot({path: join(root, "03-entradas-metodos-movil.png")});
    await mobile.context.close();

    const second = await open("qa2", 1180);
    await prices(second.page).waitFor();
    assert.doesNotMatch(await second.page.locator("body").innerText(), /180\/180|BROKEN/);
    assert.equal(sql("qa2", "SELECT count(*) FROM radar_review_checkpoints"), "0");
    await noException(second.page);
    console.log("Browser: segunda cuenta sin acceso a la cola QA; teclado y tres lecturas correctos");
    await second.context.close();
} finally {
    await browser.close();
}
