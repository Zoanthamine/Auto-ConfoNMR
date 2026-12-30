function post(url,body){return fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body)}).then(function(r){return r.json()})}
function friendlyError(e){
  var s=(e==null?'':String(e));
  if(/SMILES|parse|Sanitiz|valence|Kekuliz|explicit valence/i.test(s))return '结构式无法识别：请检查 SMILES 写法（价键、括号、电荷或芳香标记可能有误）。'+(s?'原始信息：'+s:'');
  if(/charge|电荷/i.test(s))return '电荷设置可能有误，请核对后再试。'+(s?'原始信息：'+s:'');
  if(/timeout|超时/i.test(s))return '请求超时，请稍后重试。';
  if(/not found|未找到|404/i.test(s))return '未找到对应的文件或接口。';
  if(/Host|Origin|403/i.test(s))return '当前页面来源未获允许，请通过本机服务地址访问。';
  return s||'操作失败，请稍后重试或检查输入。';
}
