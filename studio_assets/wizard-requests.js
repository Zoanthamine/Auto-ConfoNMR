  function archive(file) {
    return new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = reader.onabort = reject;
      reader.readAsDataURL(file);
    });
  }
  function failure(code,body,creating) {
    const reason = body.error || 'HTTP ' + code;
    if (code === 403) {
      clearSession();
      if (creating) status('会话已失效。请先在原站点核对建项结果，勿重发。','Session expired. Check the original site before any retry.',true);
      else status('会话不可用，请从受信应用重新打开。','Open a new session from the trusted app.',true);
      return;
    }
    if (creating || code === 409) display(null);
    if (body.project_id) $('projectId').value = body.project_id;
    if (reason === 'creation_unknown' || (creating && !code)) {
      status('建项结果未明，请在原站点核对，勿重发。','Creation uncertain. Check the original site before any retry.',true);
    } else if (code === 409) {
      status('计划冲突，请重新预览。','Conflict. Review a new preview.',true);
    } else if (reason === 'invalid_ensemble') {
      status('构象来源核验失败，请复查已登记的原件和摘要。','Check the registered ensemble file and its digest.',true);
    } else {
      status('请求失败，请核对输入与站点。','Check the selected site and inputs.',true);
    }
    const box = $('differences');
    box.replaceChildren();
    add(box,'strong',reason);
    if (body.project_id) add(box,'p',body.project_id);
    changes(box,body.differences || []);
  }
  // Serialize UI actions. Replacing the host session invalidates every pending continuation.
  async function send(path,data,done) {
    const owner = current;
    if (!owner?.token || owner.busy) return;
    owner.busy = $('controls').disabled = true;
    const creating = path === 'projects/create';
    status('正在核对…','Checking…');
    try {
      const headers = {Authorization:'Bearer ' + owner.token};
      const options = {headers,credentials:'omit',cache:'no-store',redirect:'error'};
      if (data) {
        if (data.file) {
          data.zip_base64 = await archive(data.file);
          delete data.file;
          if (current !== owner) return;
        }
        headers['Content-Type'] = 'application/json';
        options.method = 'POST';
        options.body = JSON.stringify(data);
      }
      const response = await fetch('/api/' + path,options);
      const body = await response.json();
      if (current !== owner) return;
      if (response.status !== (creating ? 201 : 200)) failure(response.status,body,creating);
      else done(body);
    } catch {
      if (current === owner) failure(0,{error:'unavailable'},creating);
    } finally {
      if (current === owner) {
        owner.busy = false;
        $('controls').disabled = !owner.token || !owner.sites;
      }
    }
  }
