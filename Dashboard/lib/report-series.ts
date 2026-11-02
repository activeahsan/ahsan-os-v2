/** Presentation only: never merge, rename or recalculate frozen metric inputs. */
export function reportSeriesLabel(key:string,keys:string[]):string {
 const [metric,source,unit,...partition]=key.split('|');
 const title=metric==='time_in_bed'?'Time in Bed':metric==='sleep_duration'?'Measured sleep':metric.replace(/[._-]+/g,' ');
 if(!source)return title;
 const base=[metric,source,unit].join('|');
 const partitions=keys.filter(k=>k.startsWith(base+'|')).sort();
 const provenance=partition.length?`Source-specific series ${partitions.indexOf(key)+1}`:'Legacy series · device/source not recorded';
 return `${title} · ${source}${unit?` · ${unit}`:''} · ${provenance}`;
}
