// Called only by the owner's button. No watchPosition, polling or server location lookup.
export function coarsePrayerLocation(latitude:number,longitude:number){
 if(!Number.isFinite(latitude)||!Number.isFinite(longitude)||Math.abs(latitude)>90||Math.abs(longitude)>180)throw new Error('Location was invalid. Enter your city instead.');
 return {latitude:Math.round(latitude*100)/100,longitude:Math.round(longitude*100)/100};
}
export function locateForPrayer():Promise<ReturnType<typeof coarsePrayerLocation>>{
 return new Promise((resolve,reject)=>{
  if(!globalThis.navigator?.geolocation){reject(new Error('Location is unavailable in this browser. Enter your city and country instead.'));return;}
  navigator.geolocation.getCurrentPosition(position=>{
   try{resolve(coarsePrayerLocation(position.coords.latitude,position.coords.longitude));}catch(e){reject(e);}
  },error=>reject(new Error(error.code===1?'Location permission was declined. You can still enter your city and country.':'Could not get your location. Try again or enter your city and country.')),
  {enableHighAccuracy:false,timeout:12000,maximumAge:0});
 });
}
