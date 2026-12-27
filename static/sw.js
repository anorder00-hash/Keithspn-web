"use strict";
// Only the public app shell is cacheable. Requests carrying private data always
// go to the server and never enter Cache Storage, even during a network failure.
const CACHE="keithspn-shell-v11";
const SHELL=["/","/app.js","/tv.js","/style.css","/wordmark.webp","/manifest.webmanifest",
  "/icon.png","/icon-192.png","/icon-512.png","/apple-touch-icon.png"];
self.addEventListener("install",event=>event.waitUntil((async()=>{
  const cache=await caches.open(CACHE);
  await cache.addAll(SHELL.map(path=>new Request(path,{credentials:"omit",cache:"reload"})));
  await self.skipWaiting();
})()));
self.addEventListener("activate",event=>event.waitUntil((async()=>{
  for(const key of await caches.keys())
    if(key.startsWith("keithspn-shell-")&&key!==CACHE)await caches.delete(key);
  await self.clients.claim();
})()));
self.addEventListener("fetch",event=>{
  const request=event.request,url=new URL(request.url);
  if(request.method!=="GET"||url.origin!==self.location.origin||url.search||request.headers.has("Authorization"))return;
  const key=url.pathname==="/index.html"?"/":url.pathname;
  if(!SHELL.includes(key))return;
  event.respondWith((async()=>{
    const cache=await caches.open(CACHE);
    try{
      const response=await fetch(new Request(url.href,{credentials:"omit",cache:"no-store"}));
      if(!response.ok)return (await cache.match(key))||response;
      if(!response.redirected)await cache.put(key,response.clone()).catch(()=>{});
      return response;
    }catch(error){
      return (await cache.match(key))||Response.error();
    }
  })());
});
