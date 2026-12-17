import { createKernel } from "/sdk/web.mjs"

const $ = selector => document.querySelector(selector)
const bytes = crypto.getRandomValues(new Uint8Array(24))
const key = Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("")
const code = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1000000).padStart(6, "0")
const ownerPrompt = $("main").hasAttribute("data-owner-prompt")
let guest
let running = false

function log(text) {
  const panel = $("#output")
  panel.textContent = (panel.textContent + text).slice(-60000)
  panel.scrollTop = panel.scrollHeight
}

function state(title, help, ready = false) {
  $("#state").textContent = title
  $("#state").toggleAttribute("data-ready", ready)
  $("#help").textContent = help
}

async function post(relative, data) {
  const response = await fetch(relative, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...data, key, code }),
    credentials: "omit",
    signal: AbortSignal.timeout(4000),
  })
  if (!response.ok) throw new Error("Host request failed")
  return response.json()
}

async function execute(argv, from) {
  running = true
  $("#run").disabled = true
  const label = from === "tab" ? argv[2] : JSON.stringify(argv)
  log("[" + from + "] $ " + label + "\n")
  try {
    const result = await guest.exec(argv[0], argv.slice(1), {
      maxBuffer: 8192, signal: AbortSignal.timeout(15000),
    })
    log(result.stdout + result.stderr)
    const exitCode = result.exitCode ?? 128
    log("\nexit " + exitCode + "\n\n")
    return { exitCode, stdout: result.stdout, stderr: result.stderr }
  } catch {
    const error = "Guest command failed, timed out or exceeded 8 KiB per stream.\n"
    log(error)
    return { exitCode: 1, stdout: "", stderr: error }
  } finally {
    running = false
    $("#run").disabled = false
  }
}

async function poll() {
  try {
    if (running) return
    const response = await post("/poll", {})
    const paired = response.state === "paired"
    $(".connect").hidden = response.state !== "waiting"
    if (paired) {
      state("Paired", "Commands from the host run here. Keep this tab open.", true)
      if (response.id && !running) {
        const answer = await execute(response.argv, "host")
        await post("/result", { id: response.id, ...answer })
      } else if (response.id) {
        await post("/result", { id: response.id, exitCode: 1, stdout: "", stderr: "Tab busy.\n" })
      }
    } else if (response.state === "waiting") {
      state("Ready", "Pair this tab to receive commands, or try the shell below.", true)
    } else {
      state("Unavailable", "Another tab is paired or the code is in use. Check the host.")
    }
  } catch {
    state("Offline", "Host unavailable. Check tab.sh serve. An interrupted command may have run.")
    $(".connect").hidden = true
  } finally {
    setTimeout(poll, 750)
  }
}

$("#clear").onclick = () => { $("#output").textContent = "" }
$("#copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("#pair").textContent)
    $("#copy").textContent = "Copied"
  } catch {
    $("#copy").textContent = "Select to copy"
  }
}
$("form").onsubmit = async event => {
  event.preventDefault()
  const command = $("#command").value.trim()
  if (!running && guest && command) {
    $("#command").value = ""
    await execute(["sh", "-c", command], "tab")
  }
}

try {
  guest = await createKernel({
    distro: { kind: "http", url: new URL("/debian.erofs", location.href).href,
              cacheTurns: false, readOnly: true },
    memoryMiB: 1024, worker: true, aslr: true,
    onProgress: event => { $("#output").textContent = "Booting Debian: " + event.stage },
  })
  const check = await guest.exec("sh", ["-c", "cat /etc/debian_version; uname -m; id -un"])
  if (check.exitCode !== 0 || !check.stdout.includes("aarch64")) throw new Error("Boot check failed")
  $("#output").textContent = "Debian " + check.stdout.trim().split("\n").join("  /  ") + "\n\n"
  if (ownerPrompt) {
    $("#pair").textContent = code
    $("#copy").textContent = "Copy number"
    $(".connect small").textContent = "Enter this tab number in the terminal running the demo. Only pair your own tab."
  } else {
    $("#pair").textContent = "./examples/unkernel/tab.sh pair " + code
  }
  $("#command").disabled = $("#run").disabled = false
  await poll()
} catch (error) {
  console.error(error)
  state("Boot failed", "Use a current browser with WebAssembly JSPI. Check the browser console.")
  log("\nCould not start the guest. " + String(error.message).slice(0, 360))
}
