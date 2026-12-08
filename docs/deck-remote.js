(() => {
  "use strict";
  const label = "coin-deck-remote-v1";
  const clientVersion = "3";
  const scripts = new Map();
  const byId = id => document.getElementById(id);
  const timedOut = "연결 시간이 초과됐습니다. 두 기기를 같은 Wi-Fi에 연결하고 다시 시도하세요.";

  function loadScript(path) {
    if (!scripts.has(path)) {
      const pending = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = path;
        script.onload = resolve;
        script.onerror = () => {
          script.remove();
          reject(new Error("리모컨 연결 모듈을 불러오지 못했습니다."));
        };
        document.head.append(script);
      });
      scripts.set(path, pending);
      pending.catch(() => scripts.delete(path));
    }
    return scripts.get(path);
  }

  function requireSecurePage() {
    if (!globalThis.crypto?.subtle) {
      throw new Error("리모컨을 연결하려면 공개 HTTPS 발표 주소를 열어 주세요.");
    }
  }

  function createCode() {
    return [...crypto.getRandomValues(new Uint8Array(8))]
      .map(byte => byte.toString(16).padStart(2, "0")).join("");
  }

  async function peerId(code) {
    const key = new TextEncoder().encode(label + ":" + code);
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", key));
    return "coin-deck-" + [...hash.slice(0, 16)]
      .map(byte => byte.toString(16).padStart(2, "0")).join("");
  }

  function errorMessage(error) {
    if (error.type === "peer-unavailable") return "노트북의 리모컨이 꺼져 있거나 연결 코드가 다릅니다.";
    if (error.type === "browser-incompatible") return "이 브라우저는 리모컨 연결을 지원하지 않습니다.";
    if (error.message?.startsWith("리모컨")) return error.message;
    return "리모컨 연결이 끊겼습니다. 연결 코드를 확인하고 다시 시도하세요.";
  }

  function host(deck) {
    const button = byId("remote-toggle");
    const dialog = byId("remote-host");
    const status = byId("remote-host-status");
    const pair = byId("remote-pair-details");
    const codeField = byId("remote-host-code");
    const link = byId("remote-host-link");
    const qr = byId("remote-qr");
    const stop = byId("remote-stop");
    let generation = 0;
    let peer, active, startupTimer;

    function reset(message) {
      generation++;
      window.clearTimeout(startupTimer);
      active = undefined;
      const oldPeer = peer;
      peer = undefined;
      oldPeer?.destroy();
      button.textContent = "휴대폰 리모컨";
      pair.hidden = true;
      stop.disabled = true;
      status.textContent = message;
    }

    function sendState() {
      if (active?.open) active.send({ type: "state", ...deck.state() });
    }

    function receiveConnection(conn, code, run) {
      if (conn.label !== label || active) {
        conn.close();
        return;
      }
      let approved = false;
      const authTimer = window.setTimeout(() => {
        if (!approved) conn.close();
      }, 8000);
      conn.on("data", message => {
        if (run !== generation || !message || typeof message !== "object") return;
        if (!approved) {
          if (active || message.type !== "pair" || message.code !== code) {
            conn.close();
            return;
          }
          approved = true;
          window.clearTimeout(authTimer);
          active = conn;
          button.textContent = "리모컨 연결됨";
          status.textContent = "휴대폰이 연결됐습니다. 창을 닫아도 조작할 수 있습니다.";
          pair.hidden = true;
          sendState();
          return;
        }
        if (active !== conn || message.type !== "command") return;
        if (message.action === "previous") deck.move(-1);
        if (message.action === "next") deck.move(1);
        if (message.action === "goto" && Number.isInteger(message.index)) {
          const { total } = deck.state();
          if (message.index >= 0 && message.index < total) deck.go(message.index);
        }
        if (message.action === "zoom" && Number.isInteger(message.index)) {
          const { captureCount } = deck.state();
          if (message.index >= 0 && message.index < captureCount) {
            if (dialog.open) dialog.close();
            deck.zoomCapture(message.index);
          }
        }
        if (message.action === "unzoom") deck.closeCapture();
        sendState();
      });
      const disconnected = () => {
        window.clearTimeout(authTimer);
        if (active !== conn) return;
        active = undefined;
        button.textContent = "휴대폰 리모컨";
        status.textContent = "휴대폰 연결이 끊겼습니다. 같은 주소로 다시 연결할 수 있습니다.";
        pair.hidden = false;
      };
      conn.on("close", disconnected);
      conn.on("error", disconnected);
    }

    async function start() {
      const run = ++generation;
      stop.disabled = false;
      status.textContent = "리모컨 연결 주소를 만드는 중입니다…";
      try {
        requireSecurePage();
        const code = createCode();
        const [id] = await Promise.all([
          peerId(code),
          loadScript("vendor/peerjs.min.js"),
        ]);
        if (run !== generation) return;
        peer = new Peer(id, { secure: true });
        startupTimer = window.setTimeout(() => {
          if (run === generation) reset(timedOut);
        }, 15000);
        peer.on("connection", conn => receiveConnection(conn, code, run));
        peer.on("error", error => {
          if (run === generation) reset(errorMessage(error));
        });
        peer.on("disconnected", () => {
          if (run === generation) reset("연결 서비스와 통신이 끊겼습니다. 리모컨 창을 다시 열어 새 코드를 받으세요.");
        });
        peer.on("open", () => {
          if (run !== generation) return;
          window.clearTimeout(startupTimer);
          const url = new URL("remote.html", location.href);
          url.searchParams.set("v", clientVersion);
          url.hash = code;
          link.value = url.href;
          codeField.textContent = code.match(/.{4}/g).join("-");
          qr.hidden = true;
          pair.hidden = false;
          status.textContent = "휴대폰으로 QR을 스캔하거나 연결 주소를 여세요.";
          loadScript("vendor/qrcode.js").then(() => {
            if (run !== generation) return;
            const image = qrcode(0, "M");
            image.addData(url.href);
            image.make();
            qr.src = image.createDataURL(5, 20);
            qr.hidden = false;
          }).catch(() => {
            if (run === generation) status.textContent = "QR을 표시할 수 없습니다. 아래 연결 주소를 복사해 휴대폰에서 여세요.";
          });
        });
      } catch (error) {
        if (run === generation) reset(errorMessage(error));
      }
    }

    button.addEventListener("click", () => {
      dialog.showModal();
      if (stop.disabled) start();
    });
    byId("remote-host-close").addEventListener("click", () => dialog.close());
    stop.addEventListener("click", () => {
      reset("연결을 해제했습니다. 리모컨 창을 다시 열면 새 코드를 받습니다.");
      dialog.close();
    });
    byId("remote-copy-link").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(link.value);
        status.textContent = "복사했습니다. 휴대폰에서 이 주소를 여세요.";
      } catch {
        link.focus();
        link.select();
        status.textContent = "연결 주소를 선택했습니다. 복사해 주세요.";
      }
    });
    document.addEventListener("coin-deck-slide", sendState);
    window.addEventListener("pagehide", () => reset(""));
  }

  function remote() {
    const form = byId("remote-form");
    const input = byId("remote-code");
    const status = byId("remote-status");
    const controls = byId("remote-controls");
    const pageText = byId("remote-page-number");
    const title = byId("remote-slide-title");
    const menu = byId("remote-slides");
    const previous = byId("remote-previous");
    const next = byId("remote-next");
    const captureTools = byId("remote-capture-tools");
    const captureChoice = byId("remote-capture-choice");
    const captureMenu = byId("remote-capture-select");
    const zoomOpen = byId("remote-zoom-open");
    const zoomClose = byId("remote-zoom-close");
    const captureStatus = byId("remote-capture-status");
    let generation = 0;
    let capturePage, lastCaptureCount;
    let peer, conn, timer;

    function reset(message) {
      generation++;
      window.clearTimeout(timer);
      conn = undefined;
      const oldPeer = peer;
      peer = undefined;
      oldPeer?.destroy();
      form.hidden = false;
      byId("remote-connect").disabled = false;
      controls.hidden = true;
      capturePage = undefined;
      lastCaptureCount = undefined;
      status.textContent = message;
    }

    function reflect(message) {
      const { index, total, titles } = message;
      if (!Number.isInteger(index) || !Number.isInteger(total) || total < 1 || total > 100 ||
          index < 0 || index >= total || !Array.isArray(titles) || titles.length !== total ||
          titles.some(text => typeof text !== "string" || text.length > 150)) return;
      window.clearTimeout(timer);
      if (!controls.hidden) {
        menu.value = String(index);
      } else {
        menu.replaceChildren(...titles.map((text, number) => new Option((number + 1) + ". " + text, number)));
        menu.value = String(index);
        form.hidden = true;
        controls.hidden = false;
        status.textContent = "노트북과 연결됐습니다.";
      }
      pageText.textContent = (index + 1) + " / " + total;
      title.textContent = titles[index];
      previous.disabled = index === 0;
      next.disabled = index === total - 1;
      const supportsCapture = Number.isInteger(message.captureCount) &&
        message.captureCount >= 0 && message.captureCount <= 8;
      const count = supportsCapture ? message.captureCount : 0;
      if (capturePage !== index || lastCaptureCount !== count) {
        captureMenu.replaceChildren(...Array.from({ length: count }, (_, slot) => new Option("캡처 " + (slot + 1), slot)));
        capturePage = index;
        lastCaptureCount = count;
      }
      const zoomed = Number.isInteger(message.zoomIndex) && message.zoomIndex >= 0 && message.zoomIndex < count;
      if (zoomed) captureMenu.value = String(message.zoomIndex);
      captureTools.hidden = false;
      captureChoice.hidden = count < 2;
      zoomOpen.textContent = zoomed && count > 1 ? "선택한 캡처 크게 보기" : "캡처 크게 보기";
      zoomOpen.hidden = zoomed && count < 2;
      zoomOpen.disabled = count === 0;
      zoomClose.hidden = !zoomed;
      captureStatus.hidden = count > 0;
      captureStatus.textContent = supportsCapture
        ? "이 장에는 확대할 캡처가 없습니다."
        : "노트북 발표자료를 새로고침한 뒤 다시 연결해 주세요.";
    }

    async function connect() {
      if (byId("remote-connect").disabled) return;
      const code = input.value.toLowerCase().replace(/[s-]/g, "");
      if (!/^[0-9a-f]{16}$/.test(code)) {
        status.textContent = "노트북에 표시된 16자리 연결 코드를 입력하세요.";
        input.focus();
        return;
      }
      const run = ++generation;
      byId("remote-connect").disabled = true;
      status.textContent = "노트북에 연결하는 중입니다…";
      try {
        requireSecurePage();
        const [id] = await Promise.all([peerId(code), loadScript("vendor/peerjs.min.js")]);
        if (run !== generation) return;
        timer = window.setTimeout(() => {
          if (run === generation) reset(timedOut);
        }, 20000);
        peer = new Peer({ secure: true });
        peer.on("open", () => {
          if (run !== generation) return;
          conn = peer.connect(id, { label, reliable: true, serialization: "json" });
          conn.on("open", () => {
            if (run === generation) conn.send({ type: "pair", code });
          });
          conn.on("data", message => {
            if (run === generation && message?.type === "state") reflect(message);
          });
          conn.on("close", () => {
            if (run === generation) reset("노트북 연결이 종료됐습니다. 다시 연결할 수 있습니다.");
          });
          conn.on("error", error => {
            if (run === generation) reset(errorMessage(error));
          });
        });
        peer.on("error", error => {
          if (run === generation) reset(errorMessage(error));
        });
        peer.on("disconnected", () => {
          if (run === generation) reset("연결 서비스와 통신이 끊겼습니다. 다시 연결해 주세요.");
        });
      } catch (error) {
        if (run === generation) reset(errorMessage(error));
      }
    }

    function command(action, index) {
      if (conn?.open && !controls.hidden) conn.send({ type: "command", action, index });
    }

    form.addEventListener("submit", event => { event.preventDefault(); connect(); });
    previous.addEventListener("click", () => command("previous"));
    next.addEventListener("click", () => command("next"));
    menu.addEventListener("change", () => command("goto", Number(menu.value)));
    zoomOpen.addEventListener("click", () => command("zoom", Number(captureMenu.value)));
    zoomClose.addEventListener("click", () => command("unzoom"));
    byId("remote-disconnect").addEventListener("click", () => reset("연결을 해제했습니다."));
    window.addEventListener("pagehide", () => reset(""));
    if (/^[0-9a-f]{16}$/i.test(location.hash.slice(1))) {
      input.value = location.hash.slice(1);
      connect();
    }
  }

  if (byId("remote-host") && window.coinDeckController) host(window.coinDeckController);
  if (byId("remote-form")) remote();
})();
