(function(){
  if(window.__iescUiReady)return;
  window.__iescUiReady=true;
  var loader=document.createElement("div");
  loader.id="iesc-page-loader";
  loader.setAttribute("role","status");
  loader.setAttribute("aria-live","polite");
  loader.innerHTML='<div class="iesc-loader-card"><span class="iesc-loader-mark" aria-hidden="true"></span><span>Loading IESC Portal…</span></div>';
  var navigationTimer=null;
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
    },110);
  }
  function add(){if(document.body&&!loader.isConnected)document.body.appendChild(loader);}
  add();
  if(document.readyState==="complete")hide();
  else window.addEventListener("load",hide,{once:true});
  window.addEventListener("pageshow",hide);
  document.addEventListener("click",function(e){
    var link=e.target.closest("a[href]");
    if(!link||e.defaultPrevented||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
    if(link.target&&link.target!=="_self")return;
    if(link.hasAttribute("download"))return;
    var url;
    try{url=new URL(link.href,location.href)}catch(_){return}
    if(url.origin!==location.origin||url.pathname===location.pathname&&url.search===location.search&&url.hash)return;
    show();
  },true);
  document.addEventListener("submit",function(e){
    if(e.defaultPrevented)return;
    var form=e.target;
    if(form&&form.method&&form.method.toLowerCase()==="dialog")return;
    show();
  },true);
  window.addEventListener("beforeunload",show);
})();