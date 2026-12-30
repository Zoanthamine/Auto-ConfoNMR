var state={structure:'',structureVersion:0,inspectRequest:0,enumRequest:0,inspected:'',preparing:false,centers:[],picked:[],linkedGroups:[],pickedBonds:[],enumVariants:[],customVariants:[],experimentRows:null,csvRows:null,structureDescriptors:null};
var taskPresets={{task_presets}};
var nmrIds={{nmr_ids}};
var polarHbondSolvents=new Set({{polar_hbond_solvents}});
var budgetProfiles={{budget_profiles}};
var moduleIds=['ann_pra','coupling','ecd','spectra','noe','dp5'];
var clusterSteps={{cluster_steps}}, nmrMethodDetails={{nmr_method_details}};
state.assignmentRows=[];state.ch2Locks=new Map();state.alignmentVersion=0;state.assignmentInput='';
state.observations=[];state.gridSource=null;state.originalBundle=null;
state.restoredAnalysis={};state.omittedAnalysis=[];
state.sourceVersion=0;state.importVersion=0;state.importing=false;state.readingCsv=false;
state.pendingCandidates=new Set();
function el(id){return document.getElementById(id)}
