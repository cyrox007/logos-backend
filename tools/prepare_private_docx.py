#!/usr/bin/env python3
"""M13.3 offline strict OOXML preparer. Never upload, publish, or fetch URLs."""
import argparse
from collections import Counter
from hashlib import sha256
from html import escape
from io import BytesIO
import json,os,posixpath,re,shutil,stat,tempfile,warnings,zipfile
from pathlib import Path,PurePosixPath
from defusedxml import ElementTree as XML
from PIL import Image
from components.editorial_article_import import _ImportSource,_PREFIX,_MAX_IMAGES
from components.editorial_drafts import _ReadingHtml

W='http://schemas.openxmlformats.org/wordprocessingml/2006/main';R='http://schemas.openxmlformats.org/officeDocument/2006/relationships';PR='http://schemas.openxmlformats.org/package/2006/relationships';CT='http://schemas.openxmlformats.org/package/2006/content-types';WP='http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing';A='http://schemas.openxmlformats.org/drawingml/2006/main'
Q=lambda ns,name:f'{{{ns}}}{name}'
WQ=lambda name:Q(W,name)
RQ=lambda name:Q(R,name)
V=lambda element,name,default=None:element.get(WQ(name),default) if element is not None else default
MAX_ARCHIVE=16*1024*1024;MAX_TOTAL=32*1024*1024;MAX_XML=2*1024*1024;MAX_IMAGE=4*1024*1024;MAX_OUTPUT=512*1024;MAX_ENTRIES=256
PARSER='logos-offline-docx/1';MIMES={'png':('image/png','PNG'),'jpg':('image/jpeg','JPEG'),'jpeg':('image/jpeg','JPEG'),'webp':('image/webp','WEBP')}
KEY=re.compile(r'[A-Za-z0-9_.:-]{1,160}')
META={'docProps/core.xml','docProps/app.xml','docProps/custom.xml','word/styles.xml','word/stylesWithEffects.xml','word/settings.xml','word/webSettings.xml','word/fontTable.xml','word/theme/theme1.xml','word/numbering.xml'}
EXACT={'[Content_Types].xml','_rels/.rels','word/document.xml','word/_rels/document.xml.rels','word/footnotes.xml','word/_rels/footnotes.xml.rels','word/endnotes.xml'}|META
class DocxDiagnostic(ValueError):
    def __init__(self,reason):super().__init__(reason);self.reason=reason

def require(condition,reason):
    if not condition:raise DocxDiagnostic(reason)

def sha(raw):return sha256(raw).hexdigest()
def plain_name(tag):return tag.rsplit('}',1)[-1]

def read_archive(raw):
    require(0<len(raw)<=MAX_ARCHIVE,'archive_size')
    require(raw.startswith(b'PK\x03\x04') and len(raw)>=22 and raw[-22:-18]==b'PK\x05\x06' and raw[-2:]==b'\x00\x00','unsupported_zip_prefix_or_comment')
    try:z=zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile:raise DocxDiagnostic('invalid_zip') from None
    parts={};seen=set();total=0
    with z:
        require(len(z.infolist())<=MAX_ENTRIES,'entry_count')
        for entry in z.infolist():
            name=entry.filename;path=PurePosixPath(name.rstrip('/'))
            require(name==entry.orig_filename and len(name)<=240 and '\\' not in name and ':' not in name and not any(ord(c)<32 for c in name) and not path.is_absolute() and all(x not in ('','.','..') for x in name.rstrip('/').split('/')) and len(path.parts)<=8,'unsafe_zip_path')
            normalized=str(path).casefold();require(normalized not in seen,'duplicate_entry');seen.add(normalized)
            mode=stat.S_IFMT(entry.external_attr>>16);require(mode in (0,stat.S_IFREG,stat.S_IFDIR),'symlink_or_special_entry')
            require(not (entry.flag_bits&1) and entry.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED),'unsupported_zip_encoding')
            if entry.is_dir():require(entry.file_size==0 and mode in (0,stat.S_IFDIR),'invalid_directory');continue
            require(mode!=stat.S_IFDIR,'invalid_directory')
            image=name.startswith('word/media/') and len(path.parts)==3 and path.suffix[1:].lower() in MIMES
            require(name in EXACT or image,'unsupported_package_part')
            limit=MAX_IMAGE if image else MAX_XML
            require(0<=entry.file_size<=limit and total+entry.file_size<=MAX_TOTAL and (entry.file_size==0 or entry.compress_size>0 and entry.file_size<=max(128,entry.compress_size*100)),'archive_expansion_limit')
            try:
                with z.open(entry) as stream:data=stream.read(limit+1);require(len(data)==entry.file_size and len(data)<=limit and not stream.read(1),'entry_size_mismatch')
            except (zipfile.BadZipFile,RuntimeError,NotImplementedError,EOFError):raise DocxDiagnostic('invalid_zip_entry') from None
            total+=len(data);parts[name]=data
    require({'[Content_Types].xml','_rels/.rels','word/document.xml'}<=parts.keys(),'missing_docx_parts')
    return parts

def parse_xml(data):
    require(len(data)<=MAX_XML,'xml_size')
    try:root=XML.fromstring(data,forbid_dtd=True,forbid_entities=True,forbid_external=True)
    except Exception:raise DocxDiagnostic('unsafe_or_invalid_xml') from None
    stack=[(root,0)];count=0
    while stack:
        node,depth=stack.pop();count+=1
        require(count<=30000 and depth<=64 and len(node.attrib)<=32,'xml_structure_limit')
        stack.extend((child,depth+1) for child in node)
    return root

def relationship_type(value):
    if value.startswith(R+'/'):return value[len(R)+1:]
    if value==PR+'/metadata/core-properties':return 'core-properties'
    raise DocxDiagnostic('unsupported_relationship_type')

def relations(parts,path,folder,allowed):
    result={}
    if path not in parts:return result
    root=parse_xml(parts[path]);require(root.tag==Q(PR,'Relationships') and len(root)<=512,'invalid_relationships')
    for node in root:
        require(node.tag==Q(PR,'Relationship') and set(node.attrib)<= {'Id','Type','Target','TargetMode'},'invalid_relationship')
        rid=node.get('Id');target=node.get('Target');mode=node.get('TargetMode','Internal');kind=relationship_type(node.get('Type',''))
        require(rid and len(rid)<=128 and rid not in result and target and len(target)<=2048 and kind in allowed,'unsupported_relationship')
        if mode=='External':require(kind=='hyperlink' and _ReadingHtml._citation_href(target),'unsafe_external_relationship')
        else:
            require(mode=='Internal' and kind!='hyperlink' and '\\' not in target and ':' not in target and not target.startswith('/') and all(x not in ('','.','..') for x in target.split('/')),'unsafe_internal_relationship')
            target=posixpath.join(folder,target);require(target in parts,'missing_relationship_target')
        result[rid]=(kind,target,mode)
    return result

def content_types(parts):
    root=parse_xml(parts['[Content_Types].xml']);require(root.tag==Q(CT,'Types'),'invalid_content_types')
    seen=set();main=False
    for node in root:
        require(node.tag in (Q(CT,'Default'),Q(CT,'Override')),'invalid_content_types');ctype=node.get('ContentType','');name=node.get('Extension') if node.tag==Q(CT,'Default') else node.get('PartName')
        require(name and name.casefold() not in seen and ctype and not re.search(r'macro|vba|activex|oleobject',ctype,re.I),'unsupported_content_type');seen.add(name.casefold())
        if node.tag==Q(CT,'Override'):
            require(name.startswith('/') and name[1:] in parts,'missing_content_part')
            if name=='/word/document.xml':main=ctype=='application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'
    require(main,'not_docx_document')

def image_info(path,raw):
    ext=PurePosixPath(path).suffix[1:].lower();mime,expected=MIMES[ext]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw)) as im:
                require(im.format==expected and 0<im.width<=10000 and 0<im.height<=10000 and im.width*im.height<=16_000_000 and getattr(im,'n_frames',1)==1,'unsupported_image_format');width,height=im.size;im.verify()
    except DocxDiagnostic:raise
    except Exception:raise DocxDiagnostic('invalid_image') from None
    return {'path':path,'sha256':sha(raw),'size':len(raw),'mime':mime,'width':width,'height':height,'extension':'jpg' if expected=='JPEG' else ext}

STYLE_LAYOUT={'spacing','ind','jc','keepNext','keepLines','widowControl','contextualSpacing','pBdr','textAlignment','suppressAutoHyphens'}
RUN_LAYOUT={'rFonts','sz','szCs','lang','kern','spacing','position','noProof','snapToGrid'}
PARA_STYLES={'normal','bodytext','listparagraph','subtitle'}
class Converter:
    def __init__(self,parts,target):
        self.parts=parts;self.target=target;self.layout=Counter();self.counts=Counter();self.bookmarks={};self.bookmark_ids={};self.bookmark_ends=set();self.par_ids={};self.foot_refs={};self.foot_order={};self.images=[];self.links=[];self.used_rels={'document':set(),'footnotes':set()};self.used_media=set();self.seq=0;self.footnotes={};self.numbering={};self.finished_numbering=set();self.table_metadata=[];self.styles={};self.used_styles=set();self.shift=0
        content_types(parts)
        top=relations(parts,'_rels/.rels','',{'officeDocument','core-properties','extended-properties','custom-properties'});require(sum(t==('officeDocument','word/document.xml','Internal') for t in top.values())==1,'missing_document_relationship')
        self.rels={'document':relations(parts,'word/_rels/document.xml.rels','word',{'styles','stylesWithEffects','settings','webSettings','fontTable','theme','numbering','footnotes','endnotes','hyperlink','image'}),'footnotes':relations(parts,'word/_rels/footnotes.xml.rels','word',{'hyperlink','image'})}
        # Safely parse every allowed XML part, including metadata not projected.
        for path in parts:
            if path.endswith('.xml') and not path.startswith('word/media/'):parse_xml(parts[path])
        doc=parse_xml(parts['word/document.xml']);require(doc.tag==WQ('document') and len(doc)==1 and doc[0].tag==WQ('body'),'unsupported_document_structure');self.body=doc[0]
        sections=[i for i,x in enumerate(self.body) if x.tag==WQ('sectPr')];require(not sections or sections==[len(self.body)-1],'unsupported_section')
        if 'word/styles.xml' in parts:
            styles=parse_xml(parts['word/styles.xml']);require(styles.tag==WQ('styles'),'invalid_styles')
            for node in styles.findall(WQ('style')):
                sid=V(node,'styleId');require(sid and sid not in self.styles,'duplicate_style');self.styles[sid]=node
            defaults=styles.find(WQ('docDefaults'))
            if defaults is not None:
                rdefault=defaults.find(WQ('rPrDefault'))
                if rdefault is not None:self.style_semantics(rdefault.find(WQ('rPr')),'default')
        if 'word/endnotes.xml' in parts:
            end=parse_xml(parts['word/endnotes.xml']);require(end.tag==WQ('endnotes') and all(V(x,'type') in ('separator','continuationSeparator') and all(y.tag in {WQ(k) for k in ('endnote','p','pPr','r','rPr','separator','continuationSeparator')} for y in x.iter()) for x in end),'endnotes_unsupported')
        if 'word/footnotes.xml' in parts:
            ft=parse_xml(parts['word/footnotes.xml']);require(ft.tag==WQ('footnotes'),'invalid_footnotes')
            for n in ft:
                require(n.tag==WQ('footnote'),'invalid_footnotes');nid=V(n,'id');require(nid is not None and re.fullmatch(r'-?\d{1,8}',nid),'invalid_footnote_id')
                if V(n,'type') in ('separator','continuationSeparator'):
                    require(all(y.tag in {WQ(k) for k in ('footnote','p','pPr','r','rPr','separator','continuationSeparator')} for y in n.iter()),'unsupported_footnote_separator');continue
                require(V(n,'type') in (None,'normal') and int(nid)>0 and nid not in self.footnotes,'duplicate_footnote');self.footnotes[nid]=n
        require(len(self.footnotes)<=128,'footnote_limit')
        if self.footnotes:require(('footnotes','word/footnotes.xml','Internal') in self.rels['document'].values(),'missing_footnotes_relationship')
        if 'word/numbering.xml' in parts:self.numroot=parse_xml(parts['word/numbering.xml'])
        else:self.numroot=None
        # All bookmark/footnote targets mapped before rendering any text.
        paragraphs=[('document',p) for p in self.body.iter(WQ('p'))]+[('footnotes',p) for n in self.footnotes.values() for p in n.iter(WQ('p'))]
        require(len(paragraphs)<=4096,'block_limit')
        for part,p in paragraphs:
            if self.heading(p)==1:self.shift=1
        for part,p in paragraphs:
            level=self.heading(p);require(not level or level+self.shift<=6,'heading_depth')
            marks=[x for x in p.iter(WQ('bookmarkStart'))];refs=[x for x in p.iter(WQ('footnoteReference'))]
            if marks or refs or level:self.seq+=1;self.par_ids[p]=f'docx-block-{self.seq}'
            for mark in marks:
                name=V(mark,'name');mid=V(mark,'id');key=(part,mid)
                require(name and len(name)<=160 and mid is not None and key not in self.bookmark_ids and name not in self.bookmarks,'duplicate_or_invalid_bookmark');self.bookmarks[name]=self.par_ids[p];self.bookmark_ids[key]=name
            for mark in p.iter(WQ('bookmarkEnd')):
                key=(part,V(mark,'id'));require(key not in self.bookmark_ends,'duplicate_bookmark_end');self.bookmark_ends.add(key)
            for ref in refs:
                nid=V(ref,'id');require(V(ref,'customMarkFollows','0') in ('0','false','off'),'custom_footnote_marker');require(nid in self.footnotes,'missing_footnote');self.foot_order.setdefault(nid,len(self.foot_order)+1);self.foot_refs.setdefault(nid,[]).append(self.par_ids[p])
        require(set(self.bookmark_ids)==self.bookmark_ends and len(self.bookmark_ids)<=1024,'unbalanced_bookmark');require(set(self.footnotes)==set(self.foot_order),'unused_footnote');require(sum(map(len,self.foot_refs.values()))<=512,'footnote_limit')
    def style_semantics(self,prop,kind):
        if prop is None:return
        for node in prop:
            name=plain_name(node.tag);value=V(node,'val','true');require(node.tag==WQ(name),'unsupported_style_semantics')
            if name in RUN_LAYOUT:continue
            if name=='color':
                require(value=='auto' or kind=='hyperlink','unsupported_style_semantics');continue
            if name=='u' and kind=='hyperlink':continue
            if name=='vertAlign' and kind=='footnote' and value=='superscript':continue
            if name in ('b','bCs','i','iCs','u','strike','highlight','vertAlign') and value in ('0','false','off','none','baseline'):continue
            if name in ('b','bCs') and kind=='heading':continue
            raise DocxDiagnostic('unsupported_style_semantics')
    def check_style(self,sid,kind,chain=()):
        if (sid,kind) in self.used_styles:return
        require(len(chain)<8 and sid not in chain,'style_cycle');node=self.styles.get(sid)
        if node is None:
            # Built-in names may be absent from an abbreviated Word export.
            require(not chain or sid.replace(' ','').casefold() in PARA_STYLES|{'defaultparagraphfont'},'unknown_base_style')
            self.used_styles.add((sid,kind));return
        self.style_semantics(node.find(WQ('rPr')),kind)
        based=V(node.find(WQ('basedOn')),'val')
        if based:self.check_style(based,kind,(*chain,sid))
        self.used_styles.add((sid,kind))
    def heading(self,p):
        prop=p.find(WQ('pPr'));style=V(prop.find(WQ('pStyle')),'val','Normal') if prop is not None else 'Normal';norm=style.replace(' ','').casefold();m=re.fullmatch(r'heading([1-6])',norm)
        if m:self.check_style(style,'heading');return int(m[1])
        if norm=='title':self.check_style(style,'heading');return 1
        require(norm in PARA_STYLES,'unsupported_paragraph_style');self.check_style(style,'paragraph');return 0
    def list_kind(self,p):
        prop=p.find(WQ('pPr'));num=prop.find(WQ('numPr')) if prop is not None else None
        if num is None:return None
        require(all(x.tag in (WQ('numId'),WQ('ilvl')) for x in num) and V(num.find(WQ('ilvl')),'val','0')=='0','complex_numbering')
        numid=V(num.find(WQ('numId')),'val');require(numid and self.numroot is not None and ('numbering','word/numbering.xml','Internal') in self.rels['document'].values(),'missing_numbering')
        if numid not in self.numbering:
            n=next((x for x in self.numroot.findall(WQ('num')) if V(x,'numId')==numid),None);require(n is not None and all(x.tag==WQ('abstractNumId') for x in n),'complex_numbering')
            aid=V(n.find(WQ('abstractNumId')),'val');a=next((x for x in self.numroot.findall(WQ('abstractNum')) if V(x,'abstractNumId')==aid),None);require(a is not None,'missing_numbering');level=next((x for x in a.findall(WQ('lvl')) if V(x,'ilvl')=='0'),None);require(level is not None,'missing_numbering')
            fmt=V(level.find(WQ('numFmt')),'val');start=V(level.find(WQ('start')),'val','1');label=V(level.find(WQ('lvlText')),'val','')
            require(start=='1' and (fmt=='bullet' or fmt=='decimal' and label=='%1.'),'complex_numbering');self.numbering[numid]='ul' if fmt=='bullet' else 'ol'
        return numid,self.numbering[numid]
    def props(self,p):
        prop=p.find(WQ('pPr'))
        if prop is None:return
        for node in prop:
            name=plain_name(node.tag);require(node.tag==WQ(name),'unsupported_paragraph_property')
            if name in ('pStyle','numPr'):continue
            if name in STYLE_LAYOUT:self.layout['paragraph:'+name]+=1;continue
            if name=='rPr':require(not self.run_styles(node),'unsupported_paragraph_run_format');continue
            raise DocxDiagnostic('unsupported_paragraph_property')
    def run_styles(self,prop,in_link=False):
        result=[];seen=set()
        for node in prop if prop is not None else ():
            name=plain_name(node.tag);require(node.tag==WQ(name) and name not in seen and not len(node),'unsupported_run_property');seen.add(name);value=V(node,'val','true')
            if name in ('b','i','strike'):
                if value not in ('0','false','off'):result.append({'b':'strong','i':'em','strike':'s'}[name])
            elif name=='u':
                require(value in ('single','true','none','0','false','off'),'unsupported_underline');
                if value in ('single','true'):result.append('u')
            elif name=='vertAlign':
                require(value in ('baseline','superscript','subscript'),'unsupported_vertical_align')
                if value!='baseline':result.append('sup' if value=='superscript' else 'sub')
            elif name in ('bCs','iCs'):
                if value not in ('0','false','off'):
                    common=prop.find(WQ('b' if name=='bCs' else 'i'));require(common is not None and V(common,'val','true') not in ('0','false','off'),'script_specific_formatting')
            elif name=='rStyle':
                require(value in ('Hyperlink','FootnoteReference','DefaultParagraphFont') and (value!='Hyperlink' or in_link),'unsupported_run_style');self.check_style(value,'hyperlink' if value=='Hyperlink' else 'footnote' if value=='FootnoteReference' else 'run')
            elif name=='color':require(value=='auto' or in_link,'unsupported_color')
            elif name in RUN_LAYOUT:self.layout['run:'+name]+=1
            else:raise DocxDiagnostic('unsupported_run_property')
        return result
    def media(self,part,drawing):
        require(self.target=='publication-draft','image_requires_article_target');require(len(self.images)<_MAX_IMAGES,'image_count_limit')
        children=list(drawing);require(len(children)==1 and children[0].tag==Q(WP,'inline'),'unsupported_floating_image');body=children[0]
        blips=list(body.iter(Q(A,'blip')));require(len(blips)==1 and blips[0].get(RQ('embed')) and not blips[0].get(RQ('link')) and not len(blips[0]),'unsupported_image_relationship')
        for n in body.iter():
            if n.tag in (Q(A,'srcRect'),Q(A,'fillRect'),Q(WP,'effectExtent')):require(all(v in ('','0') for v in n.attrib.values()),'unsupported_image_crop')
            if n.tag==Q(A,'xfrm'):require(all(v in ('0','false','off') for k,v in n.attrib.items() if k in ('rot','flipH','flipV')),'unsupported_image_transform')
            require(plain_name(n.tag) in {'inline','extent','effectExtent','docPr','cNvGraphicFramePr','graphicFrameLocks','graphic','graphicData','pic','nvPicPr','cNvPr','cNvPicPr','picLocks','blipFill','blip','srcRect','stretch','fillRect','spPr','xfrm','off','ext','prstGeom','avLst'},'unsupported_image_effect')
        rid=blips[0].get(RQ('embed'));rel=self.rels[part].get(rid);require(rel is not None and rel[0]=='image' and rel[2]=='Internal','missing_image_relationship');path=rel[1];require(path.startswith('word/media/'),'invalid_media_path');info=image_info(path,self.parts[path]);self.used_rels[part].add(rid);self.used_media.add(path)
        prop=body.find(Q(WP,'docPr'));alt=prop.get('descr','') if prop is not None else '';require(len(alt)<=300 and '\0' not in alt,'image_alt_limit');key=f'i{len(self.images)+1}';extent=body.find(Q(WP,'extent'))
        self.images.append({**info,'key':key,'alt':alt,'title':prop.get('title','') if prop is not None else '','extent_emu':dict(extent.attrib) if extent is not None else {},'part':part,'relationship_id':rid,'file':'media/'+info['sha256']+'.'+info['extension']});self.counts['image_refs']+=1
        return f'<img src="{_PREFIX}{key}" alt="{escape(alt,quote=True)}">'
    def run(self,part,run,in_link=False):
        styles=self.run_styles(run.find(WQ('rPr')),in_link=in_link);out=[]
        for node in run:
            name=plain_name(node.tag);require(node.tag==WQ(name),'unsupported_run_element')
            if name=='rPr':continue
            if name=='t':require(not len(node),'unsupported_run_element');out.append(escape(node.text or '',quote=False))
            elif name=='tab':out.append('\t');self.counts['tabs']+=1
            elif name in ('br','cr'):
                require(V(node,'type','textWrapping')=='textWrapping','unsupported_break');out.append('<br>')
            elif name=='noBreakHyphen':out.append('‑')
            elif name=='softHyphen':out.append('\u00ad')
            elif name=='footnoteReference':
                nid=V(node,'id');require(nid in self.foot_order,'missing_footnote');number=self.foot_order[nid];out.append(f'<sup><a href="#docx-note-{number}">[{number}]</a></sup>');self.counts['footnote_refs']+=1
            elif name=='footnoteRef':require(part=='footnotes','unexpected_footnote_marker');self.counts['native_note_markers']+=1
            elif name=='drawing':out.append(self.media(part,node))
            else:raise DocxDiagnostic('unsupported_run_element')
        return ''.join(f'<{tag}>' for tag in styles)+''.join(out)+''.join(f'</{tag}>' for tag in reversed(styles))
    def paragraph(self,part,p):
        self.props(p);level=self.heading(p);tag=f'h{level+self.shift}' if level else 'p';anchor=self.par_ids.get(p);out=[]
        if level:self.counts['headings']+=1
        else:self.counts['paragraphs']+=1
        for node in p:
            name=plain_name(node.tag);require(node.tag==WQ(name),'unsupported_paragraph_content')
            if name=='pPr':continue
            if name in ('bookmarkStart','bookmarkEnd','proofErr'):require(not len(node),'unsupported_paragraph_content');continue
            if name=='r':out.append(self.run(part,node));continue
            if name=='hyperlink':
                rid=node.get(RQ('id'));bookmark=V(node,'anchor');require(bool(rid)!=bool(bookmark) and not V(node,'tooltip'),'unsupported_hyperlink')
                if rid:
                    rel=self.rels[part].get(rid);require(rel is not None and rel[0]=='hyperlink' and rel[2]=='External','missing_hyperlink');href=rel[1];attr=' data-logos-citation="true"';self.used_rels[part].add(rid)
                else:require(bookmark in self.bookmarks,'unresolved_bookmark');href='#'+self.bookmarks[bookmark];attr=''
                require(all(x.tag==WQ('r') for x in node),'unsupported_hyperlink_content');label=''.join(self.run(part,x,in_link=True) for x in node);require(label and '<a ' not in label and '<img ' not in label,'unsupported_hyperlink_content');out.append(f'<a href="{escape(href,quote=True)}"{attr}>{label}</a>');self.links.append({'part':part,'href':href,'bookmark':bookmark});self.counts['links']+=1;require(self.counts['links']<=512,'link_limit');continue
            raise DocxDiagnostic('unsupported_paragraph_content')
        attr=f' id="{anchor}"' if anchor else ''
        return f'<{tag}{attr}>'+''.join(out)+f'</{tag}>'
    def blocks(self,part,parent,nested=False):
        out=[];active=None
        def close_list():
            nonlocal active
            if active:out.append(f'</{active[1]}>');self.finished_numbering.add(active[0]);active=None
        for node in parent:
            name=plain_name(node.tag);require(node.tag==WQ(name),'unsupported_block')
            if name in ('tcPr','sectPr'):
                close_list()
                if name=='sectPr':require(part=='document' and all(plain_name(x.tag) in ('pgSz','pgMar','cols','docGrid','type','pgNumType','titlePg','formProt','textDirection','bidi','rtlGutter') for x in node),'unsupported_section')
                continue
            if name=='p':
                kind=self.list_kind(node)
                if kind!=active:
                    close_list()
                    if kind:require(kind[0] not in self.finished_numbering,'discontinuous_numbering');active=kind;out.append(f'<{kind[1]}>');self.counts['lists']+=1
                value=self.paragraph(part,node);out.append('<li>'+value+'</li>' if kind else value)
            elif name=='tbl':
                close_list();require(not nested,'nested_table_unsupported');out.append(self.table(part,node))
            else:raise DocxDiagnostic('unsupported_block')
        close_list();return ''.join(out)
    def table(self,part,table):
        self.counts['tables']+=1;require(self.counts['tables']<=100,'table_limit');grid=table.find(WQ('tblGrid'));cols=len(grid) if grid is not None else None;rows=[];header_finished=False;head=[];body=[]
        table_props=table.find(WQ('tblPr'));caption=V(table_props.find(WQ('tblCaption')),'val','') if table_props is not None else '';description=V(table_props.find(WQ('tblDescription')),'val','') if table_props is not None else ''
        if table_props is not None:
            for x in table_props:
                name=plain_name(x.tag);require(x.tag==WQ(name) and name in ('tblStyle','tblW','jc','tblInd','tblBorders','shd','tblLayout','tblCellMar','tblLook','tblStyleRowBandSize','tblStyleColBandSize','tblCaption','tblDescription'),'unsupported_table_property')
                if name not in ('tblCaption','tblDescription'):self.layout['table:'+name]+=1
        if caption or description:self.table_metadata.append({'table':self.counts['tables'],'caption':caption,'description':description})
        for row in table:
            if row.tag in (WQ('tblPr'),WQ('tblGrid')):continue
            require(row.tag==WQ('tr'),'unsupported_table_content');prop=row.find(WQ('trPr'));header=prop is not None and prop.find(WQ('tblHeader')) is not None and V(prop.find(WQ('tblHeader')),'val','true') not in ('0','false','off')
            if prop is not None:
                for x in prop:
                    name=plain_name(x.tag);require(x.tag==WQ(name) and name in ('tblHeader','cantSplit','trHeight','cnfStyle','jc'),'unsupported_row_property')
                    if name!='tblHeader':self.layout['row:'+name]+=1
            if not header:header_finished=True
            require(not(header and header_finished),'noncontiguous_table_header');cells=[]
            for cell in row:
                if cell.tag==WQ('trPr'):continue
                require(cell.tag==WQ('tc'),'unsupported_table_cell');cp=cell.find(WQ('tcPr'));require(cp is None or all(plain_name(x.tag) not in ('gridSpan','vMerge','hMerge') for x in cp),'merged_cell_unsupported')
                if cp is not None:
                    for x in cp:
                        name=plain_name(x.tag);require(x.tag==WQ(name) and name in ('tcW','tcBorders','shd','tcMar','vAlign','tcFitText','noWrap','cnfStyle'),'unsupported_cell_property');self.layout['cell:'+name]+=1
                self.counts['table_cells']+=1;require(self.counts['table_cells']<=2048,'table_cell_limit');tag='th' if header else 'td';cells.append(f'<{tag}>'+self.blocks(part,cell,nested=True)+f'</{tag}>')
            require(cells and (cols is None or len(cells)==cols) and (not rows or len(cells)==rows[0]),'inconsistent_table_shape');rows.append(len(cells));(head if header else body).append('<tr>'+''.join(cells)+'</tr>')
        require(rows,'empty_table');value='<table data-logos-block="table">'+('<thead>'+''.join(head)+'</thead>' if head else '')+('<tbody>'+''.join(body)+'</tbody>' if body else '')+'</table>'
        if caption or description:value='<figure><figcaption>'+'<br>'.join(escape(x,quote=False) for x in (caption,description) if x)+'</figcaption>'+value+'</figure>'
        return value
    def convert(self):
        html=self.blocks('document',self.body)
        if self.foot_order:
            html+='<ol>'
            for nid,number in self.foot_order.items():
                value=self.blocks('footnotes',self.footnotes[nid]);backs=' '.join(f'<a href="#{target}">↩</a>' for target in self.foot_refs[nid]);html+=f'<li id="docx-note-{number}">'+value+'<p>'+backs+'</p></li>'
            html+='</ol>'
        require(html.strip() and len(html.encode())<=MAX_OUTPUT,'converted_size')
        require(self.images or any((x.text or '').strip() for x in self.body.iter(WQ('t'))),'empty_document')
        try:parser=_ImportSource(html)
        except ValueError:raise DocxDiagnostic('canonical_validation') from None
        require(set(parser.images)=={x['key'] for x in self.images},'image_mapping_mismatch')
        if self.target=='note':require(not self.images and len(html.encode())<=131072,'note_size')
        require(self.counts['footnote_refs']==sum(map(len,self.foot_refs.values())),'footnote_mapping_mismatch')
        all_media=[image_info(path,self.parts[path]) for path in sorted(self.parts) if path.startswith('word/media/')];require(sum(x['size'] for x in all_media)<=16*1024*1024,'media_total_limit')
        for info in all_media:info['file']='media/'+info['sha256']+'.'+info['extension'];info['referenced']=info['path'] in self.used_media
        self.counts['footnotes']=len(self.footnotes);self.counts['bookmarks']=len(self.bookmarks)
        return html,{'parser':PARSER,'target':self.target,'counts':dict(self.counts),'heading_shift':self.shift,'bookmarks':self.bookmarks,'footnotes':[{ 'native_id':nid,'number':n,'return_block_ids':self.foot_refs[nid]} for nid,n in self.foot_order.items()],'links':self.links,'image_refs':self.images,'media':all_media,'table_metadata':self.table_metadata,'layout_not_projected':dict(self.layout),'used_styles':[{'style_id':sid,'kind':kind} for sid,kind in sorted(self.used_styles)],'metadata_parts':sorted(set(self.parts)&META),'unused_hyperlinks':[{'part':part,'relationship_id':rid,'href':rel[1]} for part,rels in self.rels.items() for rid,rel in rels.items() if rel[0]=='hyperlink' and rid not in self.used_rels[part]]}

def prepare(source,output,identity,target):
    source=Path(source);output=Path(output);require(not source.is_symlink() and source.is_file() and source.suffix.lower()=='.docx','input_not_docx');require(not output.exists() and not output.is_symlink() and output.parent.is_dir(),'output_must_be_new_directory')
    require(target in ('note','publication-draft') and set(identity)=={'provider','document_key','tab_key','logical_role','source_revision'} and identity['provider'] in ('local','google_docs_export') and all(isinstance(v,str) and KEY.fullmatch(v) and (k!='logical_role' or len(v)<=80) for k,v in identity.items() if k!='provider'),'invalid_identity')
    flags=os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)
    with os.fdopen(os.open(source,flags),'rb') as f:
        require(stat.S_ISREG(os.fstat(f.fileno()).st_mode),'input_not_docx');raw=f.read(MAX_ARCHIVE+1)
    parts=read_archive(raw);html,manifest=Converter(parts,target).convert();manifest.update({'identity':identity,'original_sha256':sha(raw),'original_size':len(raw),'original_file':'original.docx','canonical_file':'canonical.html','canonical_sha256':sha(html.encode()),'canonical_size':len(html.encode()),'not_uploaded':True})
    manifest_bytes=json.dumps(manifest,ensure_ascii=False,sort_keys=True,indent=2).encode();require(len(manifest_bytes)<=2*1024*1024,'manifest_size')
    temp=Path(tempfile.mkdtemp(prefix='.docx-prepare-',dir=output.parent))
    try:
        def write(path,data):
            with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(data)
        write(temp/'original.docx',raw);write(temp/'canonical.html',html.encode());(temp/'media').mkdir(mode=0o700)
        for item in manifest['media']:
            path=temp/item['file']
            if not path.exists():write(path,parts[item['path']])
        write(temp/'manifest.json',manifest_bytes)
        # Reserve a unique destination before atomic replacement; never clobber
        # an existing path, including an empty directory created concurrently.
        try:output.mkdir(mode=0o700)
        except FileExistsError:raise DocxDiagnostic('output_must_be_new_directory') from None
        reserved=output.stat().st_ino
        try:os.rename(temp,output)
        except BaseException:
            try:
                if output.stat().st_ino==reserved:output.rmdir()
            except OSError:pass
            raise
    except BaseException:
        shutil.rmtree(temp,ignore_errors=True);raise
    return manifest

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source',type=Path);p.add_argument('output',type=Path);p.add_argument('--provider',choices=['local','google_docs_export'],required=True);p.add_argument('--document-key',required=True);p.add_argument('--tab-key',required=True);p.add_argument('--logical-role',required=True);p.add_argument('--source-revision',required=True);p.add_argument('--target',choices=['note','publication-draft'],required=True);args=p.parse_args()
    identity={k:getattr(args,k) for k in ('provider','document_key','tab_key','logical_role','source_revision')}
    try:manifest=prepare(args.source,args.output,identity,args.target)
    except DocxDiagnostic as exc:p.exit(2,'DOCX unsupported: '+exc.reason+'; no output written.\n')
    print('DOCX prepared offline; counts:',json.dumps(manifest['counts'],sort_keys=True),'sha256:',manifest['original_sha256'])
if __name__=='__main__':main()
