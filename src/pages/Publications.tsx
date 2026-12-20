import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { BookOpen, Search, ExternalLink } from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../lib/api';

const citationLabels: Record<string, string> = {
  BIBLIOGRAPHIC_MATCH_SUPPORTED: 'DOI and title match',
  DOI_FORMAT_REVIEW: 'DOI format review',
  REGISTRY_UPDATE_REVIEW: 'Registry update review',
  BIBLIOGRAPHIC_REVIEW_REQUIRED: 'Bibliographic review required',
  REVIEW_REQUIRED_AFTER_SOURCE_CHANGE: 'Source changed — review required',
  RETRACTED_PUBLICATION: 'Retracted — do not use as supporting evidence',
};

export default function Publications() {
  const [params] = useSearchParams();
  const [filters, setFilters] = useState({
    query: params.get('q') || '', yearFrom: '', yearTo: '', journal: '',
    citation_status: '', limit: 50, offset: 0,
  });
  const publications = useQuery({
    queryKey: ['publications', filters],
    queryFn: () => api.publications.list(filters),
  });
  const stats = useQuery({ queryKey: ['publication-stats'], queryFn: api.publications.getStats });
  const rows = publications.data || [];
  const cards = [
    ['Reference records', stats.data?.total_publications],
    ['DOI/title matches', stats.data?.bibliographic_match_supported_records],
    ['Other citation reviews', stats.data?.needs_review_records],
    ['Retracted reference records', stats.data?.retracted_reference_records],
  ] as const;
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold text-primary-900 flex items-center gap-3"><BookOpen className="w-8 h-8 text-teal-600" /> Publications & References</h1>
        <p className="text-primary-700 mt-2">Bibliography and evidence provenance. A DOI/title match verifies bibliographic identity, not the validity of a scientific claim. Retracted works remain visible for provenance only.</p>
      </div>
      {stats.isError && <p role="alert" className="card">Reference summary unavailable. Please retry when the reviewed database is available.</p>}
      {stats.data && <div className="grid md:grid-cols-4 gap-4">{cards.map(([label, value]) => <div className="card" key={label}><div className="text-sm font-semibold">{label}</div><div className="text-3xl mt-2 font-bold">{value?.toLocaleString() ?? '—'}</div></div>)}</div>}
      <div className="card grid md:grid-cols-4 gap-4">
        <label className="md:col-span-2 text-sm font-semibold"><Search className="w-4 h-4 inline mr-1" /> Search publications<input className="input mt-2" placeholder="Title, authors, DOI or reference ID" value={filters.query} onChange={e=>setFilters({...filters,query:e.target.value,offset:0})}/></label>
        <label className="text-sm font-semibold">Year from<input type="number" className="input mt-2" value={filters.yearFrom} onChange={e=>setFilters({...filters,yearFrom:e.target.value,offset:0})}/></label>
        <label className="text-sm font-semibold">Year to<input type="number" className="input mt-2" value={filters.yearTo} onChange={e=>setFilters({...filters,yearTo:e.target.value,offset:0})}/></label>
        <label className="md:col-span-2 text-sm font-semibold">Journal<input className="input mt-2" value={filters.journal} onChange={e=>setFilters({...filters,journal:e.target.value,offset:0})}/></label>
        <label className="md:col-span-2 text-sm font-semibold">Citation status<select className="input mt-2" value={filters.citation_status} onChange={e=>setFilters({...filters,citation_status:e.target.value,offset:0})}><option value="">All statuses</option>{Object.entries(citationLabels).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
      </div>
      {publications.isLoading ? <p>Loading publications…</p> : publications.isError ? <p role="alert" className="card">Unable to retrieve publications. Check the filters or retry when the data service is available. <button className="btn btn-secondary" onClick={()=>publications.refetch()}>Retry</button></p> : rows.length ? <div className="space-y-4">{rows.map((pub:any)=><PublicationCard key={pub.reference_id} publication={pub}/>)}</div> : <p className="card">No publications found.</p>}
      {!publications.isLoading && !publications.isError && (rows.length>0 || filters.offset>0) && <div className="flex justify-center gap-4">
        <button className="btn btn-secondary" disabled={filters.offset===0} onClick={()=>setFilters({...filters,offset:Math.max(0,filters.offset-filters.limit)})}>Previous</button>
        <span className="self-center text-sm">{rows.length ? `${filters.offset+1}–${filters.offset+rows.length}` : 'End of results'}</span>
        <button className="btn btn-secondary" disabled={rows.length<filters.limit} onClick={()=>setFilters({...filters,offset:filters.offset+filters.limit})}>Next</button>
      </div>}
    </div>
  );
}

function PublicationCard({publication: p}: {publication: any}) {
  const retracted = p.citation_status === 'RETRACTED_PUBLICATION';
  const matched = p.citation_status === 'BIBLIOGRAPHIC_MATCH_SUPPORTED';
  const confirmedDoi = (matched || retracted) && /^10\.\d{4,9}\/\S+$/i.test(p.registry_candidate_doi || '') ? p.registry_candidate_doi : null;
  const enrichment = [p.authors_enriched && 'authors',p.year_enriched && 'year',p.journal_enriched && 'journal'].filter(Boolean);
  return <article className={`card space-y-3 ${retracted ? 'border-red-300 bg-red-50' : ''}`}>
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-xs font-mono text-stone-600">{p.reference_id}</span>
      <span className={`rounded px-2 py-1 text-xs font-semibold ${retracted?'bg-red-100 text-red-900':matched?'bg-teal-100 text-teal-900':'bg-amber-100 text-amber-900'}`}>{citationLabels[p.citation_status] || 'Citation needs review'}</span>
    </div>
    <h2 className="text-lg font-bold">{p.title || 'Title unavailable'}</h2>
    {p.authors && <p className="text-sm">{p.authors}</p>}
    {(p.journal || p.year) && <p className="text-sm text-primary-700">{[p.journal,p.year].filter(Boolean).join(' · ')}</p>}
    <p className="text-sm">{p.citation_note || 'Citation has not been reviewed.'}</p>
    {confirmedDoi && <a className="text-teal-700 underline text-sm" href={`https://doi.org/${confirmedDoi.split('/').map(encodeURIComponent).join('/')}`} target="_blank" rel="noreferrer"><ExternalLink className="inline w-4 h-4 mr-1"/> {retracted?'Retracted article DOI':'Matched DOI'}: {confirmedDoi}</a>}
    {!confirmedDoi && p.source_doi && <p className="text-sm break-all">Source-reported DOI (not confirmed): {p.source_doi}</p>}
    {retracted && <p><a className="font-semibold text-red-800 underline" href="https://doi.org/10.1016/j.heliyon.2025.e44382" target="_blank" rel="noreferrer">Publisher retraction notice</a></p>}
    {enrichment.length>0 && <p className="text-xs text-stone-600">Registry-supplied display metadata: {enrichment.join(', ')} ({p.registry_source || 'registry'}).</p>}
    <details className="text-sm"><summary className="cursor-pointer font-semibold">Original source citation</summary><dl className="mt-2 space-y-1">{[['Title',p.source_title],['Authors',p.source_authors],['Year',p.source_year],['Journal',p.source_journal],['DOI',p.source_doi]].map(([key,value])=><div className="break-words" key={key}><dt className="inline font-semibold">{key}: </dt><dd className="inline">{value || 'Not supplied'}</dd></div>)}</dl></details>
  </article>;
}
