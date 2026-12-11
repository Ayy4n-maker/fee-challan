(function(){
  if(window.__iescUiReady)return;
  window.__iescUiReady=true;

  // Keep navigation feedback lightweight: fast pages never flash a loader.
  var loader=document.createElement("div");
  loader.id="iesc-page-loader";
  loader.setAttribute("role","status");
  loader.setAttribute("aria-live","polite");
  loader.innerHTML='<div class="iesc-loader-card"><span class="iesc-loader-mark" aria-hidden="true"></span><span>Loading IESC Portal…</span></div>';

  var navigationTimer=null;
  var prefetchTimers=new WeakMap();

  function hide(){
    if(navigationTimer){clearTimeout(navigationTimer);navigationTimer=null;}
    loader.classList.add("is-hidden");
    document.body.classList.add("iesc-page-ready");
  }

  function show(){
    if(navigationTimer)clearTimeout(navigationTimer);
    navigationTimer=setTimeout(function(){
      loader.classList.remove("is-hidden");
      navigationTimer=null;
    },160);
  }

  function add(){
    if(document.body&&!loader.isConnected)document.body.appendChild(loader);
  }

  function shouldPrefetch(url){
    return url.origin===location.origin &&
      url.pathname!==location.pathname &&
      !url.pathname.includes("/logout") &&
      !url.pathname.includes("/delete") &&
      !url.pathname.includes("/save") &&
      !url.searchParams.has("download");
  }

  function prefetch(link){
    if(!link || link.dataset.noPrefetch==="true")return;
    var href=link.href;
    var url;
    try{url=new URL(href,location.href)}catch(_){return;}
    if(!shouldPrefetch(url) || prefetchTimers.has(link))return;
    var timer=setTimeout(function(){
      prefetchTimers.delete(link);
      if(document.visibilityState==="hidden")return;
      var p=document.createElement("link");
      p.rel="prefetch";
      p.href=url.href;
      p.as="document";
      p.crossOrigin="";
      document.head.appendChild(p);
    },90);
    prefetchTimers.set(link,timer);
  }

  // Add a consistent mobile navigation drawer to every IESC LMS shell.
  // The desktop sidebar stays unchanged; on small screens it becomes an off-canvas menu.
  function setupMobileNav(){
    var sidebar=document.querySelector(".iesc-sidebar");
    if(!sidebar || document.querySelector(".iesc-mobile-menu-button"))return;
    // Keep the drawer outside .iesc-shell so parent stacking/transform contexts
    // cannot place it underneath the mobile backdrop on touch browsers.
    if(sidebar.parentNode!==document.body)document.body.appendChild(sidebar);
    var button=document.createElement("button");
    button.type="button";
    button.className="iesc-mobile-menu-button";
    button.setAttribute("aria-label","Open navigation");
    button.setAttribute("aria-controls","iesc-mobile-navigation");
    button.setAttribute("aria-expanded","false");
    button.innerHTML="☰";
    sidebar.id=sidebar.id||"iesc-mobile-navigation";
    var overlay=document.createElement("div");
    overlay.className="iesc-mobile-overlay";
    overlay.setAttribute("aria-hidden","true");
    document.body.appendChild(button);
    document.body.appendChild(overlay);

    // Keep the current route visibly selected even when a page was opened directly.
    var currentPath=location.pathname.replace(/\\/$/,"")||"/";
    sidebar.querySelectorAll("a[href]").forEach(function(link){
      try{
        var p=new URL(link.href,location.href).pathname.replace(/\\/$/,"")||"/";
        if(p===currentPath)link.classList.add("active");
      }catch(_){ }
    });

    var lastFocused=null;
    function close(){
      document.body.classList.remove("iesc-nav-open");
      button.setAttribute("aria-expanded","false");
      button.setAttribute("aria-label","Open navigation");
      button.innerHTML="☰";
      if(lastFocused && typeof lastFocused.focus==="function"){try{lastFocused.focus();}catch(_){}}
      lastFocused=null;
    }
    function open(){
      lastFocused=document.activeElement;
      document.body.classList.add("iesc-nav-open");
      button.setAttribute("aria-expanded","true");
      button.setAttribute("aria-label","Close navigation");
      button.innerHTML="×";
      setTimeout(function(){
        var first=sidebar.querySelector("a[href]");
        if(first)first.focus();
      },20);
    }
    function toggle(){
      if(document.body.classList.contains("iesc-nav-open"))close();
      else open();
    }
    button.addEventListener("click",toggle);
    overlay.addEventListener("click",close);
    // Drawer links use the browser's normal navigation behavior.
    // Do not add a close handler here; the destination page recreates the drawer.
    document.addEventListener("keydown",function(e){
      if(e.key==="Escape"){close();return;}
      if(e.key!=="Tab" || !document.body.classList.contains("iesc-nav-open"))return;
      var focusable=Array.from(sidebar.querySelectorAll("a[href],button,input,select,textarea")).filter(function(el){return !el.disabled && el.offsetParent!==null;});
      if(!focusable.length)return;
      var first=focusable[0],last=focusable[focusable.length-1];
      if(e.shiftKey && document.activeElement===first){e.preventDefault();last.focus();}
      else if(!e.shiftKey && document.activeElement===last){e.preventDefault();first.focus();}
    });
    window.addEventListener("resize",function(){if(window.innerWidth>760)close();},{passive:true});
  }
  add();
  setupMobileNav();
  // This script is deferred, so the document is already parsed. Hide the
  // transition layer now instead of waiting for every image/font to finish;
  // a slow asset must never block dropdowns or form controls.
  hide();
  window.addEventListener("pageshow",hide);

  // Warm likely next pages while the user is hovering/touching a navigation link.
  document.addEventListener("pointerover",function(e){
    var link=e.target.closest("a[href]");
    if(link)prefetch(link);
  },{passive:true});

  document.addEventListener("pointerout",function(e){
    var link=e.target.closest("a[href]");
    var timer=link&&prefetchTimers.get(link);
    if(timer){clearTimeout(timer);prefetchTimers.delete(link);}
  },{passive:true});

  document.addEventListener("click",function(e){
    var link=e.target.closest("a[href]");
    if(!link||e.defaultPrevented||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
    // Never put the page loader above an open mobile drawer when its own
    // navigation link is tapped. The browser must handle that navigation directly.
    if(link.closest(".iesc-sidebar"))return;
    if(link.target&&link.target!=="_self")return;
    if(link.hasAttribute("download"))return;
    var url;
    try{url=new URL(link.href,location.href)}catch(_){return}
    if(url.origin!==location.origin || (url.pathname===location.pathname&&url.search===location.search&&url.hash))return;
    show();
  },true);

  document.addEventListener("submit",function(e){
    if(e.defaultPrevented)return;
    var form=e.target;
    if(form&&form.method&&form.method.toLowerCase()==="dialog")return;
    show();
  },true);

  window.addEventListener("beforeunload",show);

  // Use the browser's native View Transitions API where supported without
  // changing the existing server-rendered navigation model.
  if("startViewTransition" in document && !window.matchMedia("(prefers-reduced-motion: reduce)").matches){
    document.documentElement.classList.add("iesc-view-transitions");
  }
})();