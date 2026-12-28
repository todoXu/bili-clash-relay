// ==UserScript==
// @name         解除B站区域限制（Clash中继）
// @namespace    local.bili-clash-relay
// @version      1.0
// @description  解除B站区域限制
// @author       todoXu
// @license      MIT
// @match        *://www.bilibili.com/bangumi/play/*
// @run-at       document-start
// @grant        none
// ==/UserScript==

(function () {
  "use strict";

  if (window.__biliClashRelayApiOnly__) return;
  window.__biliClashRelayApiOnly__ = true;
  window.__biliClashRelayVersion = "1.0";

  // Hide the area-limit prompt while the proxy playurl is being fetched;
  // remove it on success/failure so a real error still becomes visible.
  const AREA_LIMIT_STYLE_ID = "bili-clash-relay-hide-area-limit";
  let areaLimitStyleTimer = 0;

  function removeAreaLimitStyle() {
    if (areaLimitStyleTimer) {
      clearTimeout(areaLimitStyleTimer);
      areaLimitStyleTimer = 0;
    }
    const style = document.getElementById(AREA_LIMIT_STYLE_ID);
    if (style) style.remove();
  }

  function installAreaLimitStyle() {
    if (document.getElementById(AREA_LIMIT_STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = AREA_LIMIT_STYLE_ID;
    style.textContent = '#big-block-panel:has([class*="areaLimit_"]) { display: none !important; }';
    const parent = document.head || document.documentElement;
    if (!parent) {
      document.addEventListener("DOMContentLoaded", installAreaLimitStyle, { once: true });
      return;
    }
    parent.appendChild(style);
    areaLimitStyleTimer = setTimeout(() => {
      areaLimitStyleTimer = 0;
      removeAreaLimitStyle();
    }, 12000);
  }

  installAreaLimitStyle();

  // Lift the fixed list height only on multi-language menus. Single-track
  // menus keep their native layout.
  const SUBTITLE_MENU_STYLE_ID = "bili-clash-relay-subtitle-menu";

  function installSubtitleMenuStyle() {
    if (document.getElementById(SUBTITLE_MENU_STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = SUBTITLE_MENU_STYLE_ID;
    style.textContent = `
      .bpx-player-ctrl-subtitle-menu:has(.bpx-player-ctrl-subtitle-language-item + .bpx-player-ctrl-subtitle-language-item) .bui-panel-wrap,
      .bpx-player-ctrl-subtitle-menu:has(.bpx-player-ctrl-subtitle-language-item + .bpx-player-ctrl-subtitle-language-item) .bui-panel-item,
      .bpx-player-ctrl-subtitle-menu:has(.bpx-player-ctrl-subtitle-language-item + .bpx-player-ctrl-subtitle-language-item) .bui-area,
      .bpx-player-ctrl-subtitle-menu:has(.bpx-player-ctrl-subtitle-language-item + .bpx-player-ctrl-subtitle-language-item) .bpx-player-ctrl-subtitle-major-content {
        height: auto !important;
        max-height: none !important;
      }
    `;
    const parent = document.head || document.documentElement;
    if (!parent) {
      document.addEventListener("DOMContentLoaded", installSubtitleMenuStyle, { once: true });
      return;
    }
    parent.appendChild(style);
  }

  installSubtitleMenuStyle();

  const RELAY = "http://127.0.0.1:7899";
  const PLAYURL_PATHS = new Set([
    "/pgc/player/web/playurl",
    "/pgc/player/web/v2/playurl",
  ]);

  const nativeFetch = window.fetch.bind(window);
  const nativeXhrOpen = XMLHttpRequest.prototype.open;

  function resolveUrl(input) {
    let raw = input;
    if (input instanceof Request) raw = input.url;
    else if (input instanceof URL) raw = input.href;
    try {
      return new URL(String(raw), location.href);
    } catch (_) {
      return null;
    }
  }

  function isPlayUrl(url) {
    return !!url
      && url.hostname === "api.bilibili.com"
      && PLAYURL_PATHS.has(url.pathname);
  }

  function hintedArea() {
    const title = document.title || "";
    if (/(僅|仅)限?港澳(臺|台)?/.test(title)) return "hk";
    if (/(僅|仅)限?(臺|台)(灣|湾)/.test(title)) return "tw";
    if (/(僅|仅)限.*((東|东)南(亞|亚)|泰國|泰国|新加坡|馬來西亞|马来西亚)|泰國|泰国/.test(title)) return "sea";
    return "";
  }

  const REMEMBERED_AREA_KEY = "bili-clash-relay-area";
  let rememberedAreaFallback = null;

  function rememberedArea() {
    try {
      const stored = localStorage.getItem(REMEMBERED_AREA_KEY);
      if (stored !== null) return stored;
    } catch (_) {}
    return rememberedAreaFallback;
  }

  function rememberArea(area) {
    rememberedAreaFallback = area;
    try {
      localStorage.setItem(REMEMBERED_AREA_KEY, area);
    } catch (_) {}
  }

  function candidateAreas() {
    const areas = [];
    const add = (area) => { if (!areas.includes(area)) areas.push(area); };
    const remembered = rememberedArea();
    if (remembered !== null) add(remembered);
    add(hintedArea());
    add("");
    add("cn");
    add("sea");
    add("hk");
    add("tw");
    return areas;
  }

  function readAccessKey() {
    try {
      return localStorage.getItem("access_key") || "";
    } catch (_) {
      return "";
    }
  }

  function toRelayUrl(url, area) {
    const params = new URLSearchParams(url.search);
    if (!params.has("module") && /\/bangumi\//.test(location.pathname)) {
      params.set("module", "bangumi");
    }
    if (area) params.set("area", area);
    const accessKey = readAccessKey();
    if (accessKey && !params.has("access_key")) params.set("access_key", accessKey);
    return `${RELAY}${url.pathname}?${params.toString()}`;
  }

  function getMethod(input, init) {
    if (init && init.method) return String(init.method).toUpperCase();
    if (input instanceof Request) return input.method.toUpperCase();
    return "GET";
  }

  // Redirect the page's own playurl API requests to the local relay.
  window.fetch = function (input, init) {
    const target = resolveUrl(input);
    if (isPlayUrl(target) && getMethod(input, init) === "GET") {
      const relayUrl = toRelayUrl(target, hintedArea());
      if (input instanceof Request) {
        return nativeFetch(new Request(relayUrl, input), init);
      }
      return nativeFetch(relayUrl, init);
    }
    return nativeFetch(input, init);
  };

  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    if (String(method).toUpperCase() === "GET") {
      const target = resolveUrl(url);
      if (isPlayUrl(target)) {
        url = toRelayUrl(target, hintedArea());
      }
    }
    return nativeXhrOpen.call(this, method, url, ...rest);
  };

  // Some bangumi pages embed an area-limited playurl in the HTML and never
  // issue a playurl request. In that case, ask the relay and reload the
  // existing player with the proxied play data.
  function playableInfo(json) {
    const info = json?.result?.video_info ?? json?.result;
    return json?.code === 0 && info && (info.dash || info.durl) ? info : null;
  }

  function preferredQuality() {
    try {
      const m = document.cookie.match(/(?:^|;\s*)CURRENT_QUALITY=(\d+)/);
      if (m) return m[1];
    } catch (_) {}
    try {
      const quality = window.player?.getQuality?.();
      if (quality && quality.nowQ) return String(quality.nowQ);
    } catch (_) {}
    return "64";
  }

  async function fetchRelayPlayInfo(blocked) {
    const result = blocked?.result;
    const arc = result?.arc || {};
    const episodeId = result?.supplement?.ogv_episode_info?.episode_id;
    if (!arc.cid || !episodeId) return null;
    const baseParams = new URLSearchParams({
      avid: String(arc.aid ?? ""),
      cid: String(arc.cid ?? ""),
      qn: preferredQuality(),
      type: "",
      otype: "json",
      ep_id: String(episodeId),
      fourk: "1",
      fnver: "0",
      fnval: "4048",
      session: "",
      module: "bangumi",
    });
    const accessKey = readAccessKey();
    if (accessKey) baseParams.set("access_key", accessKey);
    for (const area of candidateAreas()) {
      const params = new URLSearchParams(baseParams);
      if (area) params.set("area", area);
      let response;
      try {
        response = await nativeFetch(`${RELAY}/pgc/player/web/playurl?${params.toString()}`, {
          credentials: "omit",
          headers: { Accept: "application/json" },
        });
      } catch (_) {
        continue;
      }
      if (!response.ok) {
        response.body?.cancel?.();
        continue;
      }
      let json;
      try {
        json = await response.json();
      } catch (_) {
        continue;
      }
      const info = playableInfo(json);
      if (info) {
        rememberArea(area);
        return info;
      }
    }
    return null;
  }

  function makeProxyPlayInfo(blocked, info) {
    const data = JSON.parse(JSON.stringify(blocked));
    const result = data.result || (data.result = {});
    result.play_video_type = "dash";
    result.video_info = info;
    data.video_info = info;
    delete result.play_check;
    if (Array.isArray(result.plugins)) {
      for (const plugin of result.plugins) {
        if (plugin?.name === "AreaLimitPanel") {
          plugin.config = { ...(plugin.config || {}), is_block: false };
        }
      }
    }
    return data;
  }

  let handledSsrKey = "";
  let handlingSsr = false;

  function fixSsrPlayInfo() {
    const player = window.player;
    const blocked = window.__playinfo__;
    if (!player || typeof player.updateRequestConfig !== "function" || typeof player.reload !== "function") return;
    if (document.readyState === "loading") return;
    try {
      if (typeof player.isInitialized === "function" && !player.isInitialized()) return;
    } catch (_) {}
    const result = blocked?.result;
    if (!result || result.play_video_type !== "none") {
      removeAreaLimitStyle();
      return;
    }
    const arc = result.arc || {};
    const episodeId = result.supplement?.ogv_episode_info?.episode_id;
    if (!arc.cid || !episodeId) return;
    const key = `${location.pathname}|${arc.cid}|${episodeId}`;
    if (key === handledSsrKey || handlingSsr) return;
    handlingSsr = true;
    handledSsrKey = key;
    fetchRelayPlayInfo(blocked)
      .then((info) => {
        if (!info) {
          removeAreaLimitStyle();
          return;
        }
        const data = makeProxyPlayInfo(blocked, info);
        let autoplayEnabled = true;
        try {
          autoplayEnabled = player.getAutoplay?.() !== false;
        } catch (_) {}
        player.updateRequestConfig({
          reqHttpPlayUrlInfo: () => Promise.resolve({ status: 200, data }),
        });
        const reloaded = player.reload();
        const stopAutoplay = () => {
          if (autoplayEnabled) return;
          try {
            player.pause();
          } catch (_) {}
        };
        if (reloaded && typeof reloaded.then === "function") {
          reloaded.then(() => {
            stopAutoplay();
            removeAreaLimitStyle();
          }).catch((error) => {
            removeAreaLimitStyle();
            console.warn("[bili-clash-relay] player reload failed", error);
          });
        } else {
          setTimeout(() => {
            stopAutoplay();
            removeAreaLimitStyle();
          }, 1500);
        }
      })
      .catch((error) => {
        removeAreaLimitStyle();
        console.warn("[bili-clash-relay] SSR proxy failed", error);
      })
      .finally(() => { handlingSsr = false; });
  }

  // The new bangumi page uses client-side episode/season navigation while its
  // play address is SSR data. Force a full page load for episode and season
  // changes so the new page gets processed by the SSR hook above.
  function forceEpisodeFullNavigation() {
    function resolveEpisode(url) {
      if (!url) return null;
      try {
        const resolved = new URL(String(url), location.href);
        if (resolved.origin !== location.origin) return null;
        if (!/^\/bangumi\/play\/(?:ep|ss)\d+/.test(resolved.pathname)) return null;
        if (resolved.pathname === location.pathname) return null;
        return resolved;
      } catch (_) {
        return null;
      }
    }

    document.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = event.target && event.target.closest
          ? event.target.closest("a[href*='/bangumi/play/ep'], a[href*='/bangumi/play/ss']")
        : null;
      if (!anchor || !anchor.href || anchor.target) return;
      const target = resolveEpisode(anchor.href);
      if (!target) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      location.assign(target.href);
    }, true);

    const originalPushState = history.pushState;
    const originalReplaceState = history.replaceState;
    history.pushState = function (data, unused, url) {
      if (url != null) {
        const target = resolveEpisode(url);
        if (target) {
          location.assign(target.href);
          return;
        }
      }
      return originalPushState.apply(this, arguments);
    };
    history.replaceState = function (data, unused, url) {
      if (url != null) {
        const target = resolveEpisode(url);
        if (target) {
          location.replace(target.href);
          return;
        }
      }
      return originalReplaceState.apply(this, arguments);
    };
  }

  forceEpisodeFullNavigation();

  function restoreCommentSection() {
    const module = document.querySelector("#comment-module");
    if (!module) return;
    const component = module.querySelector("bili-comments[data-params]");
    if (!component) return;
    const params = (component.getAttribute("data-params") || "").split(",");
    if (params.length !== 2 || params.every((value) => /^[1-9]\d*$/.test(value)) === false) return;
    if (module.style.getPropertyValue("display") === "none") {
      module.style.removeProperty("display");
    }
  }

  setInterval(() => {
    fixSsrPlayInfo();
    restoreCommentSection();
  }, 800);
})();
