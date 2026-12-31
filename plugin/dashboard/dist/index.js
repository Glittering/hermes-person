/* Hermes Dashboard 插件 · 白裙少女陪伴端（P3.3）
 *
 * 无构建步骤的 IIFE：通过宿主 window.__HERMES_PLUGIN_SDK__ / window.__HERMES_PLUGINS__
 * 注册一个标签页组件，组件内用 iframe 直接嵌入本地 8790 陪伴端（文字/语音/实时语音流）。
 * 仅标准浏览器 API；Node 下通过 module.exports 暴露纯函数供单测使用。
 */
(function (global) {
  "use strict";

  var PLUGIN_NAME = "hermes-person";
  var DEFAULT_APP_URL = "http://127.0.0.1:8790/";
  var DEFAULT_IFRAME_TITLE = "白裙少女 · Hermes 陪伴端";
  var IFRAME_ALLOW = "microphone; autoplay; clipboard-read; clipboard-write";

  function resolveAppUrl(win) {
    var raw = win && win.__HERMES_PERSON_URL__;
    if (typeof raw === "string" && raw.trim()) {
      try {
        var u = new URL(raw.trim());
        if (u.protocol === "http:" || u.protocol === "https:") return u.href;
      } catch (e) {
        /* 非法地址回退默认 */
      }
    }
    return DEFAULT_APP_URL;
  }

  function displayEndpoint(url) {
    try {
      var u = new URL(url);
      if (u.protocol !== "http:" && u.protocol !== "https:") return String(url);
      var pathPart = u.pathname === "/" ? "" : u.pathname;
      return u.host + pathPart + u.search;
    } catch (e) {
      return String(url);
    }
  }

  /* 纯视图函数：工具栏（标题/地址/刷新/新窗口）+ 填满剩余高度的 iframe */
  function buildView(React, opts) {
    var url = opts.url;
    var reloadKey = opts.reloadKey;
    var onReload = opts.onReload;
    var h = React.createElement;
    return h(
      "div",
      { className: "hp-plugin-root", "data-hermes-person-plugin": "1" },
      h(
        "div",
        { className: "hp-plugin-bar" },
        h(
          "div",
          { className: "hp-plugin-brand" },
          h("span", { className: "hp-plugin-dot", "aria-hidden": "true" }),
          h("span", { className: "hp-plugin-title" }, "白裙少女 · Hermes 陪伴端"),
          h("span", { className: "hp-plugin-url", title: url }, displayEndpoint(url))
        ),
        h(
          "div",
          { className: "hp-plugin-actions" },
          h(
            "button",
            {
              type: "button",
              className: "hp-plugin-btn",
              onClick: onReload,
              title: "重新加载陪伴端页面",
              "aria-label": "刷新陪伴端"
            },
            "刷新"
          ),
          h(
            "a",
            {
              className: "hp-plugin-btn hp-plugin-link",
              href: url,
              target: "_blank",
              rel: "noopener noreferrer",
              title: "在浏览器新标签页打开陪伴端"
            },
            "新窗口打开"
          )
        )
      ),
      h(
        "div",
        { className: "hp-plugin-frame-wrap" },
        h("iframe", {
          key: reloadKey,
          className: "hp-plugin-frame",
          src: url,
          title: DEFAULT_IFRAME_TITLE,
          allow: IFRAME_ALLOW
        })
      )
    );
  }

  function createComponent(sdk, win) {
    var React = sdk.React;
    var hooks = sdk.hooks || {};
    var useState = hooks.useState || React.useState;
    var useCallback = hooks.useCallback || React.useCallback;

    function HermesPersonPage() {
      var url = resolveAppUrl(win);
      var state = useState(0);
      var reloadKey = state[0];
      var setReloadKey = state[1];
      var onReload = useCallback(function () {
        setReloadKey(function (k) {
          return k + 1;
        });
      }, []);
      return buildView(React, { url: url, reloadKey: reloadKey, onReload: onReload });
    }

    HermesPersonPage.displayName = "HermesPersonPage";
    return HermesPersonPage;
  }

  function registerHermesPerson(win) {
    if (!win || typeof win !== "object") return false;
    var sdk = win.__HERMES_PLUGIN_SDK__;
    var registry = win.__HERMES_PLUGINS__;
    if (!sdk || !registry || typeof registry.register !== "function") return false;
    var React = sdk.React;
    if (!React || typeof React.createElement !== "function") return false;
    registry.register(PLUGIN_NAME, createComponent(sdk, win));
    return true;
  }

  var api = {
    PLUGIN_NAME: PLUGIN_NAME,
    DEFAULT_APP_URL: DEFAULT_APP_URL,
    DEFAULT_IFRAME_TITLE: DEFAULT_IFRAME_TITLE,
    IFRAME_ALLOW: IFRAME_ALLOW,
    resolveAppUrl: resolveAppUrl,
    displayEndpoint: displayEndpoint,
    buildView: buildView,
    createComponent: createComponent,
    registerHermesPerson: registerHermesPerson
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (typeof window !== "undefined") {
    try {
      registerHermesPerson(window);
    } catch (e) {
      if (window.console && typeof window.console.warn === "function") {
        window.console.warn("[hermes-person] 注册 Dashboard 插件失败", e);
      }
    }
  }
})(typeof window !== "undefined" ? window : this);
