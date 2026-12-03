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
    function close(){document.body.classList.remove("iesc-nav-open");button.setAttribute("aria-expanded","false");button.setAttribute("aria-label","Open navigation");button.innerHTML="☰";}
    function toggle(){var open=!document.body.classList.contains("iesc-nav-open");if(open){document.body.classList.add("iesc-nav-open");button.setAttribute("aria-expanded","true");button.setAttribute("aria-label","Close navigation");button.innerHTML="×";setTimeout(function(){var first=sidebar.querySelector("a[href]");if(first)first.focus();},20);}else close();}
    button.addEventListener("click",toggle);
    overlay.addEventListener("click",close);
    sidebar.addEventListener("click",function(e){if(e.target.closest("a[href]"))close();});
    document.addEventListener("keydown",function(e){if(e.key==="Escape")close();});
  }
  add();
  setupMobileNav();
  if(document.readyState==="complete")hide();
  else window.addEventListener("load",hide,{once:true});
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