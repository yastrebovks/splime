"""Host approval stays discoverable and requires a successful exact review."""
from .test_chat_ui2 import js


def test_host_approval_is_visible_with_explained_prerequisite_before_review():
    js('''const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');
const f={id:'f',source_digest:'digest',provenance:'generated',dependencies:['pandas'],state:'draft'};
const choice=new HostCodeChoice({},{});choice.choice('f').placement='host';
const html=choice.panel(f),approve=html.match(/<button[^>]*data-code-host="approve"[^>]*>/)?.[0];
if(!approve||!approve.includes('disabled')||!html.includes('Approve code on this computer'))throw Error('Host approval disappears before review');
if(!html.includes('Review dependencies first')||!html.includes('wheel metadata'))throw Error('Prerequisites/metadata disclosure missing');
const review=html.match(/<button[^>]*data-code-host="review"[^>]*>/)?.[0];if(!review?.includes('disabled'))throw Error('Missing consents may still post');''')


def test_checks_refresh_disabled_states_without_rendering_text_input_changes():
    js('''const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');let renders=0;
const f={id:'f',source_digest:'digest',provenance:'generated',dependencies:['pandas'],state:'draft'},choice=new HostCodeChoice({},{render:()=>renders++});choice.choice('f').placement='host';
for(const field of ['risk','metadata'])choice.input({dataset:{codeHostId:'f',codeHostField:field},type:'checkbox',checked:true});
let html=choice.panel(f),review=html.match(/<button[^>]*data-code-host="review"[^>]*>/)?.[0];if(review.includes('disabled')||renders!==2)throw Error('Review never enables after checked consent');
choice.input({dataset:{codeHostId:'f',codeHostField:'access'},type:'textarea',value:'{'});if(renders!==2)throw Error('Typing rerenders the editor');
choice.reviews.set('f',{solution_id:'f',source_digest:'digest',state:'ready',lock:{total_bytes:42,python_version:'3.13',machine:'aarch64',packages:[]}});
html=choice.panel(f);if(html.match(/<button[^>]*data-code-host="approve"[^>]*>/)[0].includes('disabled'))throw Error('Reviewed code cannot be approved');
choice.input({dataset:{codeHostId:'f',codeHostField:'risk'},type:'checkbox',checked:false});if(!choice.panel(f).match(/<button[^>]*data-code-host="approve"[^>]*>/)[0].includes('disabled'))throw Error('Withdrawn consent still enables approval');''')


def test_failed_review_keeps_explanation_and_visible_disabled_approval():
    js('''const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');let calls=0;
const f={id:'f',source_digest:'digest',provenance:'generated',dependencies:['pandas'],state:'draft'};
const choice=new HostCodeChoice({call:async()=>{calls++;throw {publicMessage:'A package condition was invalid <unsafe>',code:'sandbox_dependency_resolution_failed'};},isSessionLoss:()=>false},{function:()=>f,owner:()=>1,owns:()=>true,render:()=>{}});Object.assign(choice.choice('f'),{placement:'host',risk:true,metadata:true});
await choice.action('review','f');const html=choice.panel(f);if(calls!==1||!html.includes('role="alert"')||!html.includes('invalid &lt;unsafe&gt;'))throw Error('Review error not explained safely');
if(!html.match(/<button[^>]*data-code-host="approve"[^>]*>/)?.[0].includes('disabled'))throw Error('Failed review removes or enables approval');''')


def test_approval_never_posts_without_current_exact_review_and_consents():
    js('''const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');let calls=0;
const f={id:'f',source_digest:'digest',provenance:'generated',dependencies:['pandas'],state:'draft'},client={call:async()=>{calls++;return {id:'saved'};},isSessionLoss:()=>false};
const choice=new HostCodeChoice(client,{function:()=>f,owner:()=>1,owns:()=>true,render:()=>{}});Object.assign(choice.choice('f'),{placement:'host',risk:true,metadata:true});
for(const review of [null,{solution_id:'another',source_digest:'digest',state:'ready'},{solution_id:'f',source_digest:'old',state:'ready'},{solution_id:'f',source_digest:'digest',state:'failed'}]){choice.reviews.set('f',review);await choice.action('approve','f');}
choice.reviews.set('f',{solution_id:'f',source_digest:'digest',state:'ready'});choice.choice('f').metadata=false;await choice.action('approve','f');if(calls)throw Error('Approval posted without exact successful review/current consent');''')


def test_approval_posts_only_reviewed_source_and_lock_and_does_not_execute():
    js('''const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');const calls=[];
globalThis.location={hash:''};const f={id:'f',source_digest:'digest',provenance:'generated',dependencies:[],state:'draft'};
const choice=new HostCodeChoice({call:async(path,options)=>{calls.push({path,...options});return {id:'approved-version'};},isSessionLoss:()=>false},{function:()=>f,owner:()=>1,owns:()=>true,render:()=>{}});Object.assign(choice.choice('f'),{placement:'host',risk:true});choice.reviews.set('f',{id:'review',digest:'lock-digest',solution_id:'f',source_digest:'digest',state:'ready'});
await choice.action('approve','f');if(calls.length!==1||calls[0].path!=='/functions/f/approve-host')throw Error('Approval launched extra work');const body=calls[0].body;if(body.source_digest!=='digest'||body.review_id!=='review'||body.review_digest!=='lock-digest'||body.confirmations.join()!=='host_generated_code')throw Error('Approval lost exact identity');if(location.hash!=='function/approved-version')throw Error('Approved version not opened');''')


def test_late_review_cannot_clear_another_session_operation():
    js('''const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');let finish;
const f={id:'f',source_digest:'digest',provenance:'generated',dependencies:[],state:'draft'};
const choice=new HostCodeChoice({call:()=>new Promise(resolve=>finish=resolve),isSessionLoss:()=>false},{function:()=>f,owner:()=>1,owns:()=>false,render:()=>{}});Object.assign(choice.choice('f'),{placement:'host',risk:true});
const old=choice.action('review','f');choice.reset();const fresh={id:'fresh',action:'review'};choice.pending=fresh;choice.busy=true;finish({id:'old'});await old;if(choice.pending!==fresh||!choice.busy||choice.reviews.size)throw Error('Old request changed fresh owner state');''')
