// Read exactly the single-sample ZIP32 format written by RegisteredReport.
// No general-purpose extraction, compression, path resolution or HTML preview.
function reportZipIndex(buffer){
  const view=new DataView(buffer),data=new Uint8Array(buffer);
  const u16=p=>view.getUint16(p,true),u32=p=>view.getUint32(p,true);
  const decoder=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
  function requireZip(valid){if(!valid)throw Error('Invalid Studio sample ZIP')}
  const end=data.length-22;
  requireZip(end>0&&u32(end)===0x06054b50&&u32(end+4)===0&&u16(end+20)===0);
  const count=u16(end+10),directory=u32(end+16);
  requireZip(count>=2&&count===u16(end+8)&&directory+u32(end+12)===end);

  // The standard ZIP checksum catches damaged file data even before a
  // separately obtained SHA-256 or inventory is available.
  const table=new Uint32Array(256);
  for(let i=0;i<256;i++){
    let value=i;
    for(let bit=0;bit<8;bit++)value=(value>>>1)^((value&1)?0xedb88320:0);
    table[i]=value;
  }
  let central=directory,local=0,root;
  const files=[],attachments=[];
  for(let i=0;i<count;i++){
    requireZip(central+46<=end&&u32(central)===0x02014b50&&u32(local)===0x04034b50);
    const length=u16(central+28),size=u32(central+24);
    const start=local+30+length,finish=start+size;
    // Both headers must describe the same contiguous, stored, regular file.
    // No optional fields, comments, alternate disks, gaps or aliased data.
    requireZip(length>0&&length<=240&&central+46+length<=end&&finish<=directory);
    requireZip(u16(central+4)===0x0314&&u16(central+6)===20&&u16(central+10)===0&&
               u32(central+12)===0x00210000&&size>0&&size===u32(central+20)&&
               u32(central+30)===0&&u32(central+34)===0&&u32(central+38)===0x01800000&&
               u32(central+42)===local&&u16(local+28)===0);
    for(let j=0;j<24;j++)requireZip(data[local+4+j]===data[central+6+j]);
    const encoded=data.subarray(central+46,central+46+length);
    requireZip(encoded.every((b,j)=>b===data[local+30+j]));
    const path=decoder.decode(encoded),slash=path.indexOf('/'),name=path.slice(slash+1);
    if(!i){
      root=path.slice(0,slash);
      requireZip(/^report-[A-Za-z0-9][A-Za-z0-9_-]*-release_[a-f0-9]{32}$/.test(root));
    }
    requireZip(path.startsWith(root+'/')&&u16(central+8)===(name==='诊断报告.html'?0x800:0));
    if(name!=='诊断报告.html'&&name!=='report.sha256'){
      requireZip(reportAttachmentPath(name));
      attachments.push(name);
    }
    let crc=0xffffffff;
    for(let p=start;p<finish;p++)crc=(crc>>>8)^table[(crc^data[p])&255];
    requireZip((~crc>>>0)===u32(central+16));
    files.push({webkitRelativePath:path,size,arrayBuffer:()=>buffer.slice(start,finish)});
    local=finish;
    central+=46+length;
  }
  requireZip(local===directory&&central===end);
  const folder=reportFolderIndex(files);
  for(const name of ['诊断报告.html','report.sha256',...attachments]){
    requireZip(folder.find(name).state==='ok');
  }
  return {folder,attachments};
}

function compareZipDigest(file,hex){
  const input=el('reportZipExpected'),status=el('reportZipStatus');
  el('reportZipReview').hidden=false;
  el('reportZipName').textContent=file.name;
  el('reportZipDigest').textContent=hex;
  input.oninput=()=>{
    const expected=input.value.trim().toLowerCase();
    let state='pending',message='尚未核对整包摘要。请从可信渠道获取。';
    if(expected){
      if(!/^[0-9a-f]{64}$/.test(expected)){
        state='error';message='请完整输入 64 位十六进制摘要。';
      }else if(expected===hex){
        state='match';message='整包摘要一致。请另核下方的文件和清单。';
      }else{
        state='different';message='整包摘要不一致。请勿解压，先向发送方核实。';
      }
    }
    status.dataset.state=state;status.textContent=message;
  };
  input.oninput();
}

async function checkReportZip(input){
  const file=input.files[0];
  if(!file)return;
  input.value='';
  const selection=beginReport();
  if(!/\.zip$/i.test(file.name)||!file.size||file.size>32*1024*1024){
    reportStatus('error','请选择不超过 32 MiB 的单样品 ZIP。');return;
  }
  reportStatus('checking','正在核对样品 ZIP…');
  try{
    const bytes=await file.arrayBuffer(),hex=await reportDigest(bytes);
    if(selection!==reportSelection)return;
    compareZipDigest(file,hex);
    const {folder,attachments}=reportZipIndex(bytes);
    await scanReport(selection,folder,attachments);
  }catch{
    if(selection===reportSelection)
      reportStatus('error','无法核对原包。请检查 ZIP 格式、文件是否齐全和路径冲突。');
  }
}
