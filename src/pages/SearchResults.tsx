import { useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../lib/api';

type Row = Record<string,string | number | null>;
export default function SearchResults() {
  const [params]=useSearchParams();const q=(params.get('q') || '').trim();
  const result=useQuery<Record<string,Row[]>>({queryKey:['global-search',q],queryFn:()=>api.search.global(q),enabled:q.length>=2});
  return <div className="space-y-6"><h1 className="text-3xl font-bold">Search results</h1><p>Results for “{q}”</p>
    {q.length<2 ? <p>Enter at least two characters to search.</p> : result.isLoading ? <p>Searching…</p> : result.isError ? <p role="alert">Search could not be completed. Please retry when the data service is available.</p> : Object.entries(result.data || {}).map(([kind,rows])=><section className="card" key={kind}><h2 className="mb-3 text-xl font-bold capitalize">{kind}</h2>{rows.length ? <ul className="space-y-2">{rows.map((row,index)=>{
      const id=String(row.plant_id || row.compound_id || row.target_key || row.reference_id || '');
      const label=String(row.accepted_scientific_name || row.plant_name_raw || row.compound_name_raw || row.display_name || row.title || id);
      return <li key={`${id}-${index}`}>{kind==='references' ? <span>{label}<span className="ml-2 text-xs font-semibold text-stone-700">{row.citation_status==='RETRACTED_PUBLICATION' ? 'Retracted — do not use as evidence' : row.citation_status==='BIBLIOGRAPHIC_MATCH_SUPPORTED' ? 'DOI/title match' : 'Citation needs review'}</span> <Link className="ml-2 text-teal-700 underline" to={`/publications?q=${encodeURIComponent(id)}`}>View citation</Link></span> : <Link className="text-teal-700 underline" to={`/${kind}/${encodeURIComponent(id)}`}>{label}</Link>}{kind==='plants' && <span className="ml-2 text-xs text-stone-600">{row.taxonomy_status==='REVIEWED_PLANT' ? 'Reviewed plant' : row.taxonomy_status==='REVIEWED_NONPLANT' ? 'Reviewed non-plant' : 'Taxonomy requires review'}</span>}</li>;
    })}</ul>:<p>No matching records.</p>}</section>)}
  </div>;
}
