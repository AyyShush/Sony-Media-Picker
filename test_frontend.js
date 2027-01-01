const vm=require('vm'), fs=require('fs'), assert=require('assert');
class Element{
 constructor(tag='div'){this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.attributes={};this.className='';this.value='';this.textContent='';this.hidden=false;this.checked=false;this.style={setProperty(){}};this.classList={toggle:(c,on)=>{let cs=new Set(this.className.split(' ').filter(Boolean));if(on??!cs.has(c))cs.add(c);else cs.delete(c);this.className=[...cs].join(' ')}}}
 append(...items){for(const item of items){this.children.push(item);if(item&&typeof item==='object')item.parent=this}}
 replaceChildren(...items){this.children=[];this.append(...items)}
 querySelector(sel){return this.querySelectorAll(sel)[0]||null}
 querySelectorAll(sel){let out=[];for(const item of this.children){if(!(item instanceof Element))continue;if(sel[0]==='.'&&item.className.split(' ').includes(sel.slice(1)))out.push(item);out.push(...item.querySelectorAll(sel))}return out}
 setAttribute(k,v){this.attributes[k]=v}
 removeAttribute(k){delete this[k]}
 closest(sel){let item=this;while(item){if(sel[0]==='.'&&item.className.split(' ').includes(sel.slice(1)))return item;item=item.parent}return null}
 addEventListener(){}
 showModal(){this.open=true}
 close(){this.open=false}
}
const html=fs.readFileSync('sony_gallery.py','utf8').split('PAGE = r"""')[1].split('"""')[0];
const js=fs.readFileSync('page.js','utf8');
const elements={};
for(const match of html.matchAll(/<(\w+)[^>]*\bid="([^"]+)"[^>]*>/g))elements[match[2]]=new Element(match[1]);
elements.sort.value='newest';elements.savedFilter.value='all';elements.group.checked=true;elements.tileSize.value='200';
const options=['all','latest','today','yesterday','week','month','custom','unknown'].map(r=>{const b=new Element('button');b.dataset.range=r;const n=new Element('span');n.className='n';b.append(n);return b});
const doc={getElementById:id=>elements[id],querySelectorAll:sel=>sel==='.date-option'?options:elements.gallery.querySelectorAll(sel),createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text}),documentElement:new Element('html'),addEventListener(){}};
let savedCalls=[],restoreCalls=0,connectCalls=[],settingsCalls=0;let tripFixture=[],tripSync={folder:"Camera Library/Trip metadata",remote:""};const fixtures=[];let libraryFixture=[{key:'a',name:'test.jpg',path:'Trip/test.jpg',size:100,date:'2026-12-22',day:'2026-12-22',date_source:'capture',media:'jpeg',format:'JPG',preview:true},{key:'b',name:'clip.mp4',path:'Trip/clip.mp4',size:200,date:'2026-12-21',day:'2026-12-21',date_source:'modified',media:'video',format:'MP4',video:true}];let transferProfiles={},modeSetups={};let settings={manage_wifi:true,manage_vpn:true,restore_after:true,camera_uuid:'11111111-1111-1111-1111-111111111111',internet_uuid:'22222222-2222-2222-2222-222222222222',remote:'gdrive',remote_folder:'Sony-A6000',queue_uploads:true,auto_upload:true};const status=()=>({counts:{pending:savedCalls.length},jobs:[],settings:{...settings},recovery:null,camera_active:false,profiles:[{uuid:settings.camera_uuid,kind:'wifi',name:'DIRECT-A6000',camera:true},{uuid:settings.internet_uuid,kind:'wifi',name:'Home Wi-Fi',camera:false}],active:[],vpn:{state:'connected'},remotes:['gdrive']});
const ctx=vm.createContext({document:doc,console,Intl,Date,performance,setInterval:()=>0,confirm:()=>true,fetch:async(path,req)=>{const body=JSON.parse(req.body);const ok=data=>({ok:true,json:async()=>data});if(path==='trips')return ok({trips:tripFixture,sync:tripSync});if(path==='trip-save'){const trip={trip_id:body.id||'mock-trip',revision:'saved-revision',updated:Date.now(),data:body.data};tripFixture=[{id:trip.trip_id,versions:[trip]}];return ok({trip,trips:tripFixture,sync:tripSync})}if(path==='trip-sync'){tripSync={folder:body.folder,remote:body.remote};return ok({trips:tripFixture,sync:tripSync,uploaded:1,downloaded:0})}if(path==='trip-batch'){const trip=tripFixture[0].versions[0];trip.data.batches.push({...body.batch,date:'2026-12-31',id:'batch'});return ok({trip,trips:tripFixture,sync:tripSync})}if(path==='library')return ok({files:libraryFixture,folder:'/mock'});if(path==='mode-setups'){if(body.action==='save'||body.action==='save-and-apply'){modeSetups[body.mode]=body.values;if(body.action==='save-and-apply')settings={...settings,...body.values,ui:{...body.values.ui,setup_complete:true}}}return ok({setups:modeSetups})}if(path==='transfer-profiles'){if(body.action==='save')transferProfiles[body.name]=body.values;if(body.action==='delete')delete transferProfiles[body.name];return ok({profiles:transferProfiles})}if(path==='system-status'||path==='workflow-status')return ok(status());if(path==='configure'){settingsCalls++;settings={...settings,...body.preferences};return ok(settings)}if(path==='restore'){restoreCalls++;return ok({message:'Restored',settings})}if(path==='cloud-list')return ok({remote:body.remote,path:body.path,entries:body.path?[{name:'clip.mp4',directory:false,size:200,modified:'2026-12-24'}]:[{name:'Trips',directory:true,navigable:true,path:'Trips',size:0,modified:'2026-12-24'}]});if(path==='cloud-mkdir')return ok({path:(body.path?body.path+'/':'')+body.name});if(path==='usb-discover')return ok({devices:[{path:'/mock-camera',label:'SONY',device:'/dev/sdb1'}]});if(path==='dji-scan')return ok({devices:[{address:'AA:BB:CC:DD:EE:FF',name:'Osmo Action 4',seen:true}]});if(path==='connect'){connectCalls.push(body);return ok({address:'10.0.0.1',folder:'/mock',mode:body.mode,photos:fixtures.map((x,i)=>body.mode==='usb'?({...x,relative:i%2?'DCIM/Folder2/'+x.name:'DCIM/Folder1/'+x.name,video:i===1,previewable:i!==1}):({...x}))})}if(path==='save'){savedCalls.push(body);return ok(body.direct?{bytes:1000,uploaded:true,cloud_path:'Trip/file.jpg'}:{bytes:1000,saved:'file.jpg'})}throw Error(path)}});
vm.runInContext(js,ctx);
function run(code){return vm.runInContext(code,ctx)}
for(let i=0;i<7;i++){const delta=[0,0,1,4,14,60,null][i];const day=delta===null?'':run('dayAgo('+delta+')');fixtures.push({id:i,name:'DSC000'+(i+1)+'.jpg',day,date:day?day+'T'+(i===0?'15':'12')+':00:00':'',size:1000+i,quality:'6000x4000',import_status:i===4?'match':'new'})}
(async()=>{
 await new Promise(r=>setImmediate(r));
 assert.equal(elements.filterPanel.hidden,true);
 assert.equal(elements.layout.hidden,true);
 run("renderImportActivity({active:true,stage:'Receiving originals',bytes:4096,files:2,file:'test.ARW',elapsed:7,log:'Camera connected'})");
 assert.equal(elements.importMonitor.hidden,false);
 assert.equal(elements.importStage.textContent,'Receiving originals');
 assert.equal(elements.importFiles.textContent,2);
 assert.equal(elements.importLog.textContent,'Camera connected');
 run("renderImportActivity({active:false,stage:'Cancelled',error:'Cancelled safely'})");
 assert.equal(elements.cancelImport.hidden,true);
 elements.dismissImport.onclick();
 assert.equal(elements.importMonitor.hidden,true);
 run("renderUploadDashboard({counts:{uploading:1,uploaded:1},stats:{uploading:{bytes:200},uploaded:{bytes:100}},progress:{file:'a.jpg',bytes:200,sent:200,stage:'Verifying cloud copy'}})");
 assert.equal(elements.queueState.textContent,'Verifying cloud copy');
 assert(Math.abs(elements.uploadOverall.value-100/3)<0.01);

 assert.equal(run('libraryRows.length'),2);
 elements.libType.value='video';elements.libType.onchange();assert.equal(run('libraryFiltered.length'),1);
 run('openLibPreview(libraryFiltered[0])');assert.equal(elements.libVideo.hidden,false);
 assert.equal(elements.libVideo.src,'library-file/b/view');
 elements.libClose.onclick();elements.libType.value='all';elements.libType.onchange();
 elements.libSearch.value='test.jpg';elements.libSearch.oninput();assert.equal(run('libraryFiltered.length'),1);
 elements.libAll.onclick();assert.equal(run('libraryPicked.size'),1);elements.libClear.onclick();
 elements.navImport.onclick();assert.equal(elements.libraryScreen.hidden,true);
 
 assert.equal(elements.setupWizard.open,true);
 await elements.wizardSkip.onclick();
 assert.equal(elements.setupWizard.open,false);
 assert.equal(settings.ui.setup_complete,true);
 elements.openWizard.onclick();
 assert.equal(elements.setupWizard.open,true);
 await elements.wizardSkip.onclick();
 elements.prefTheme.value='light';elements.prefTheme.onchange();
 assert.equal(doc.documentElement.dataset.theme,'light');
 assert.equal(run('collectUi().theme'),'light');
 elements.backupChoice.value='local';elements.backupChoice.onchange();assert.equal(run('prefs().queue_uploads'),false);assert.equal(run('prefs().auto_upload'),false);
 elements.backupChoice.value='drive';elements.backupChoice.onchange();assert.equal(run('prefs().queue_uploads'),true);assert.equal(run('prefs().auto_upload'),true);
 elements.backupChoice.value='later';elements.backupChoice.onchange();assert.equal(run('prefs().queue_uploads'),true);assert.equal(run('prefs().auto_upload'),false);
 elements.backupChoice.value='drive';elements.backupChoice.onchange();
 elements.transferMode.value='airmtp';elements.transferMode.onchange();assert.equal(elements.airStart.value,run('dayAgo(6)'));assert.equal(elements.airEnd.value,run('dayAgo(0)'));
 elements.airDatePreset.value='all';elements.airDatePreset.onchange();assert.equal(elements.airStart.value,'');assert.equal(elements.airEnd.value,'');
 elements.transferMode.value='smartphone';elements.transferMode.onchange();
 elements.backupChoice.value='drive';elements.backupChoice.onchange();
 elements.profileName.value='Holiday';await elements.saveProfile.onclick();assert.equal(transferProfiles.Holiday.ui.mode,'smartphone');
 elements.remoteFolder.value='Something else';elements.transferProfile.value='Holiday';await elements.applyProfile.onclick();assert.equal(elements.remoteFolder.value,'Sony-A6000');
 await elements.removeProfile.onclick();assert.equal(Object.keys(transferProfiles).length,0);
 await elements.connect.onclick();
 assert.equal(elements.filterPanel.hidden,false);
 elements.selectNew.onclick();assert.equal(run('picked.size'),run("photos.filter(p=>p.import_status==='new').length"));elements.clear.onclick();

 assert(connectCalls[0].preferences.manage_vpn);assert.equal(connectCalls[0].preferences.remote,'gdrive');
 assert.equal(run('filtered.length'),7);
 for(const [r,n] of [['today',2],['yesterday',1],['week',4],['month',5],['latest',2],['unknown',1],['all',7]]){options.find(x=>x.dataset.range===r).onclick();assert.equal(run('filtered.length'),n,r)}
 options.find(x=>x.dataset.range==='custom').onclick();elements.fromDate.value=run('dayAgo(4)');elements.toDate.value=run('dayAgo(1)');elements.toDate.onchange();assert.equal(run('filtered.length'),2);
 options.find(x=>x.dataset.range==='all').onclick();elements.group.checked=false;elements.sort.value='oldest';elements.sort.onchange();assert.equal(run('filtered[0].id'),5);
 elements.sort.value='name';elements.sort.onchange();assert.equal(run('filtered[0].id'),0);
 elements.search.value='0003';elements.search.oninput();assert.equal(run('filtered.length'),1);elements.search.value='';elements.search.oninput();
 elements.savedFilter.value='match';elements.savedFilter.onchange();assert.equal(run('filtered[0].id'),4);elements.savedFilter.value='all';elements.savedFilter.onchange();
 run('pick(0,true);pick(3,true,true)');assert.equal(run('picked.size'),4);elements.clear.onclick();assert.equal(run('picked.size'),0);
 run('openPreview(filtered[0]);movePreview(1)');assert.equal(run('previewId'),1);elements.toggle.onclick();assert.equal(run('picked.size'),1);elements.original.onclick();assert(elements.preview.src.includes('/full?v='));
 elements.clear.onclick();options.find(x=>x.dataset.range==='today').onclick();elements.all.onclick();assert.equal(run('picked.size'),2);
 elements.dateFolders.checked=true;await elements.download.onclick();assert.equal(savedCalls.length,2);assert(savedCalls.every(x=>x.date_folders===true&&x.queue_upload===true));assert.equal(restoreCalls,1);assert(settingsCalls>0);assert.equal(run('picked.size'),0);assert.equal(run("photos.filter(x=>x.import_status==='saved').length"),2);
 elements.savedFilter.value='saved';elements.savedFilter.onchange();assert.equal(run('filtered.length'),2);elements.reset.onclick();assert.equal(run('filtered.length'),7);
 // Dedicated screens and independent, persisted mode setup choices.
 elements.showSettings.onclick();assert.equal(elements.settingsScreen.hidden,false);assert.equal(elements.layout.hidden,true);
 elements.showUploads.onclick();assert.equal(elements.uploadsScreen.hidden,false);assert.equal(elements.settingsScreen.hidden,true);
 elements.navImport.onclick();assert.equal(elements.layout.hidden,false);
 elements.editModeSetup.onclick();assert.equal(elements.setupWizard.open,true);
 elements.wizardMode.value='airmtp';elements.wizardMode.onchange();elements.wizardNext.onclick();
 assert.equal(elements.wizardAirOptions.hidden,false);assert.equal(elements.wizardDirectOptions.hidden,true);
 elements.wizardDates.value='month';elements.wizardRaw.checked=true;elements.wizardJpeg.checked=false;elements.wizardVideo.checked=true;elements.wizardOther.checked=false;
 elements.wizardNext.onclick();elements.wizardBackup.value='local';elements.wizardBackup.onchange();
 await elements.wizardNext.onclick();assert.equal(elements.setupWizard.open,false);
 assert.equal(modeSetups.airmtp.ui.air_preset,'month');assert.equal(modeSetups.airmtp.queue_uploads,false);
 elements.transferMode.value='smartphone';elements.transferMode.onchange();
 elements.editModeSetup.onclick();elements.wizardNext.onclick();
 assert.equal(elements.wizardAirOptions.hidden,true);assert.equal(elements.wizardDirectOptions.hidden,false);
 elements.wizardRange.value='today';elements.wizardNext.onclick();elements.wizardBackup.value='later';elements.wizardRemote.value='gdrive';elements.wizardFolder.value='JPEG backup';elements.wizardBackup.onchange();
 await elements.wizardNext.onclick();assert.equal(modeSetups.smartphone.ui.range,'today');assert.equal(modeSetups.smartphone.queue_uploads,true);assert.equal(modeSetups.smartphone.auto_upload,false);
 elements.transferMode.value='airmtp';elements.transferMode.onchange();assert.equal(elements.airDatePreset.value,'month');assert.equal(elements.airJpeg.checked,false);assert.equal(elements.backupChoice.value,'local');
 elements.transferMode.value='smartphone';elements.transferMode.onchange();assert.equal(elements.backupChoice.value,'later');assert.equal(elements.remoteFolder.value,'JPEG backup');assert.equal(elements.prefRange.value,'today');
 elements.editModeSetup.onclick();elements.wizardMode.value='inbox';elements.wizardMode.onchange();elements.wizardNext.onclick();assert.equal(elements.wizardNetOptions.hidden,true);await elements.wizardSkip.onclick();assert.equal(modeSetups.inbox,undefined);
 elements.transferMode.value='dji';elements.transferMode.onchange();assert.equal(elements.djiPanel.hidden,false);assert.equal(elements.airPanel.hidden,true);
 await elements.djiScan.onclick();assert.equal(elements.djiDevice.value,'AA:BB:CC:DD:EE:FF');
 await elements.connect.onclick();assert.equal(connectCalls.at(-1).mode,'dji');assert.equal(connectCalls.at(-1).dji_address,'AA:BB:CC:DD:EE:FF');
 run("renderImportActivity({active:true,mode:'dji',stage:'Downloading DJI original',bytes:4096,total:8192,speed:2048})");
 assert.equal(elements.importBar.value,4096);assert.equal(elements.importBar.max,8192);assert(elements.importAdvice.textContent.includes('50%'));
 elements.editModeSetup.onclick();assert.equal(elements.wizardMode.value,'dji');elements.wizardNext.onclick();assert.equal(elements.wizardDirectOptions.hidden,true);assert.equal(elements.wizardAirOptions.hidden,true);await elements.wizardSkip.onclick();
 elements.transferMode.value='usb';elements.transferMode.onchange();
 assert.equal(elements.usbPanel.hidden,false);assert.equal(elements.djiPanel.hidden,true);
 await elements.usbScan.onclick();assert.equal(elements.usbSource.value,'/mock-camera');
 elements.editModeSetup.onclick();elements.wizardNext.onclick();
 assert.equal(elements.wizardUsbOptions.hidden,false);assert.equal(elements.wizardNetOptions.hidden,true);
 elements.wizardUsbAlbum.value='Venezuela';elements.wizardUsbTree.checked=true;elements.wizardNext.onclick();
 elements.wizardBackup.value='later';elements.wizardRemote.value='gdrive';elements.wizardFolder.value='Camera Trips';elements.wizardBackup.onchange();await elements.wizardNext.onclick();
 assert.equal(modeSetups.usb.ui.usb_album,'Venezuela');assert.equal(modeSetups.usb.ui.usb_tree,true);
 await elements.connect.onclick();assert.equal(connectCalls.at(-1).mode,'usb');assert.equal(connectCalls.at(-1).usb_source,'/mock-camera');
 options.find(x=>x.dataset.range==='all').onclick();elements.usbFolderFilter.value='DCIM/Folder1';elements.usbFolderFilter.onchange();assert.equal(run('filtered.length'),4);
 elements.usbPickType.value='new';elements.usbPick.onclick();assert.equal(run('picked.size'),run("filtered.filter(p=>p.import_status==='new').length"));
 elements.importView.value='list';await elements.importView.onchange();assert.equal(elements.gallery.dataset.view,'list');
 elements.usbAll.onclick();assert.equal(run('picked.size'),7);
 elements.usbAlbum.value='Venezuela';elements.usbAlbum.oninput();
 elements.usbCloudFolder.value='Trips';elements.usbCloudFolder.oninput();assert.equal(elements.remoteFolder.value,'Trips');
 const lastSaveCount=savedCalls.length,lastRestoreCount=restoreCalls;
 await elements.download.onclick();
 assert.equal(savedCalls.length-lastSaveCount,7);
 assert(savedCalls.slice(lastSaveCount).every(x=>x.album==='Venezuela'&&x.keep_tree&&x.queue_upload));
 assert.equal(restoreCalls,lastRestoreCount);
 await elements.usbBrowseCloud.onclick();assert.equal(elements.cloudScreen.hidden,false);assert.equal(elements.cloudRows.children.length,1);
 await run("loadCloud('Trips')");assert.equal(run('cloudPath'),'Trips');
 elements.cloudNew.value='Action 4';await elements.cloudCreate.onclick();assert.equal(run('cloudPath'),'Trips/Action 4');
 await elements.cloudUse.onclick();assert.equal(elements.layout.hidden,false);assert.equal(elements.remoteFolder.value,'Trips/Action 4');assert.equal(elements.usbCloudFolder.value,'Trips/Action 4');
 await elements.navTrips.onclick();assert.equal(elements.tripScreen.hidden,false);elements.tripName.value='Venezuela';elements.tripAlbum.value='Venezuela/Action 4';elements.tripParent.value='Camera Library';elements.tripNoteKind.value='folder';elements.tripNoteTarget.value='Action 4';elements.tripNoteText.value='Beach footage';elements.tripAddNote.onclick();await elements.tripSave.onclick();assert.equal(tripFixture[0].versions[0].data.notes[0].text,'Beach footage');
 elements.tripRemote.value='gdrive';await elements.tripSync.onclick();assert.equal(tripSync.remote,'gdrive');
 elements.tripUse.onclick();assert.equal(elements.layout.hidden,false);assert.equal(elements.usbAlbum.value,'Venezuela/Action 4');assert.equal(elements.importTripName.textContent,'Trip: Venezuela');
 elements.backupChoice.value='direct';elements.backupChoice.onchange();assert.equal(elements.queueUploads.checked,false);assert.equal(elements.download.textContent,'Upload originals directly');
 elements.usbAll.onclick();elements.importTripNote.value='Direct original backup';const directBefore=savedCalls.length;
 await elements.download.onclick();assert.equal(savedCalls.length-directBefore,7);assert(savedCalls.slice(directBefore).every(x=>x.direct&&!x.queue_upload));assert.equal(tripFixture[0].versions[0].data.batches[0].destination,'direct');assert.equal(tripFixture[0].versions[0].data.batches[0].note,'Direct original backup');
 assert(elements.modeSetupSummary.textContent.includes('Cloud only'));
 assert.equal(run("photos.filter(p=>p.import_status==='cloud').length"),7);
 run("busy=true;setView('cloud')");assert.equal(elements.footer.hidden,false);run('busy=false');
 elements.importTripClear.onclick();assert.equal(elements.usbAlbum.value,'Venezuela');assert.equal(elements.remoteFolder.value,'Trips/Action 4');
 elements.libSearch.value='';elements.libFolderFilter.value='Trip';elements.libType.value='all';elements.libDate.value='all';assert(run("libMatches({path:'Trip/Day 1/File.jpg'})"));assert(!run("libMatches({path:'Trip2/Day 1/File.jpg'})"));
 elements.libFolderFilter.value='';
 await elements.navLibrary.onclick();elements.libView.value='filmstrip';await elements.libView.onchange();assert.equal(elements.libGrid.dataset.view,'filmstrip');
 elements.prefTheme.value='aero';elements.prefTheme.onchange();assert.equal(doc.documentElement.dataset.theme,'aero');
  console.log('PASS: USB discovery, folder filtering, select entire camera, album and cloud queue; DJI scan, connect, progress and wizard; guided steps, local/cloud choices, recent AirMTP defaults, select new files, JS date presets & custom ranges, grouping, sort, search, saved filters, shift selections, previews, full preview, download flow, reset.');
})().catch(e=>{console.error(e);process.exitCode=1});
