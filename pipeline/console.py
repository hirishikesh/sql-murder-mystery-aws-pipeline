"""Package a console-only controller when the workstation has no AWS profile."""
import argparse
import inspect
import json
import secrets
from pathlib import Path

from benchmark import log_report, matrix
from stack import bundle_hashes,template


def controller(event,context):
    import boto3, json, os, time, hashlib
    from datetime import datetime
    from botocore.exceptions import ClientError
    env=os.environ
    raw=env['RAW']
    done=env['PROCESSED']
    name=raw[:-4]
    s3=boto3.client('s3')
    logs=boto3.client('logs')
    def write(key,data):
        s3.put_object(Bucket=done,Key='audit/'+key,Body=json.dumps(data).encode(),ContentType='application/json')
    def read(bucket,key):
        return s3.get_object(Bucket=bucket,Key=key)['Body'].read()
    rec=event['Records'][0]['s3']
    marker=rec['object']['key']
    if rec['bucket']['name']!=raw or marker not in ('smoke.go','matrix.go'):
        raise ValueError('Bad trigger')
    try:
        s3.put_object(Bucket=done,Key='audit/'+marker+'.lock',Body=b'1',IfNoneMatch='*')
    except ClientError as exc:
        if exc.response['ResponseMetadata']['HTTPStatusCode']==412:
            return
        raise
    rows=[]
    stage='preflight'
    try:
        order=list(matrix())
        smoke='10k_plain_1'
        order.remove(smoke)
        if marker=='smoke.go':
            order=[smoke]
        else:
            rows=json.loads(read(done,'audit/smoke.json'))
            if len(rows)!=1 or rows[0]['run']!=smoke or not rows[0]['correct']:
                raise ValueError('No verified smoke trial')
        cfg=boto3.client('athena').get_work_group(WorkGroup=name)['WorkGroup']['Configuration']
        if not cfg['EnforceWorkGroupConfiguration'] or cfg['BytesScannedCutoffPerQuery']!=268435456:
            raise ValueError('No enforced scan cutoff')
        hashes=json.loads(env['BUNDLES'])
        for run in order:
            stage=run
            if context.get_remaining_time_in_millis()<100000:
                raise TimeoutError('Controller budget')
            source=run.split('_')[0]
            blob=read(raw,source+'.zip')
            if hashlib.sha256(blob).hexdigest()!=hashes[source]:
                raise ValueError('Wrong bundle')
            started=time.perf_counter()
            s3.put_object(Bucket=raw,Key='input/'+run+'.zip',Body=blob,IfNoneMatch='*')
            upload=(time.perf_counter()-started)*1000
            for _ in range(145):
                time.sleep(1)
                try:
                    m=json.loads(read(done,'metrics/'+run+'.json'))
                    break
                except s3.exceptions.NoSuchKey:
                    pass
            else:
                raise TimeoutError('No downstream measurement')
            if m['run']!=run or not m['correct'] or not m['sns_message_id'] or m['backend']!='athena':
                raise ValueError('Result verification')
            m['upload_ms']=upload
            m['client_observed_ms']=(time.perf_counter()-started)*1000
            eventtime=datetime.fromisoformat(m['transform']['event_at'].replace('Z','+00:00'))
            m['event_to_publish_ms']=(m['analysis']['published_at']-eventtime.timestamp())*1000
            m['rows_per_s']=m['input_rows']*1000/m['event_to_publish_ms']
            rows.append(m)
            write('progress.json',rows)
        stage='cloudwatch'
        for key,fn in [('transform','transform'),('analysis','analyze')]:
            pending={m[key]['request_id']:m[key] for m in rows}
            for _ in range(12):
                pages=logs.get_paginator('filter_log_events').paginate(
                    logGroupName='/aws/lambda/'+name+'-'+fn,filterPattern='"REPORT RequestId:"')
                for pg in pages:
                    for ev in pg['events']:
                        msg=ev['message']
                        if not msg.startswith('REPORT RequestId:'):
                            continue
                        rid=msg.split()[2]
                        if rid in pending:
                            meta=pending.pop(rid)
                            meta['raw_cloudwatch_report']=msg
                            meta['report_timestamp_ms']=ev.get('timestamp')
                            meta.update(log_report(msg))
                            meta['gb_seconds']=float(meta['memory_mb'])*meta['billed_ms']/1024000
                if not pending:
                    break
                time.sleep(3)
            if pending:
                raise TimeoutError('CloudWatch missing REPORT')
        write('smoke.json' if marker=='smoke.go' else 'athena.json',rows)
    except Exception as e:
        write('failure.json',dict(stage=stage,completed=len(rows),kind=type(e).__name__,
                                  code=getattr(e,'response',{}).get('Error',{}).get('Code')))
        raise


def package(folder,tag):
    hashes=bundle_hashes(folder)
    stack=template(tag,hashes)
    resources=stack['Resources']
    name='mystery-'+tag
    raw=name+'-raw'
    done=name+'-processed'
    arn='arn:aws:s3:::'
    group='arn:aws:athena:eu-north-1:'+'$'+'{AWS::AccountId}:workgroup/'+name
    def add(key,kind,**props):
        resources[key]={'Type':'AWS::'+kind,'Properties':props}
    def get(key):
        return {'Fn::GetAtt':[key,'Arn']}
    def allow(action,r):
        return dict(Effect='Allow',Action=action.split(),Resource=r)
    add('DriverLog','Logs::LogGroup',LogGroupName='/aws/lambda/'+name+'-driver',RetentionInDays=1)
    policies=[
        allow('logs:CreateLogStream logs:PutLogEvents',get('DriverLog')),
        allow('logs:FilterLogEvents',[get('TransformLog'),get('AnalyzeLog')]),
        allow('athena:GetWorkGroup',{'Fn::Sub':group}),
        allow('s3:GetObject',[arn+raw+'/'+k+'.zip' for k in hashes]+[arn+done+'/metrics/*',arn+done+'/audit/smoke.json']),
        allow('s3:PutObject',[arn+raw+'/input/*',arn+done+'/audit/*']),
        allow('s3:ListBucket',arn+done)]
    add('DriverRole','IAM::Role',
        AssumeRolePolicyDocument=resources['TransformRole']['Properties']['AssumeRolePolicyDocument'],
        Policies=[dict(PolicyName='Measure',PolicyDocument={'Version':'2012-10-17','Statement':policies})])
    source="import re\nSIZES="+repr(list(hashes))+'\n'+ '\n'.join(
        inspect.getsource(x) for x in [matrix,log_report,controller])
    compile(source,'index.py','exec')
    add('Driver','Lambda::Function',FunctionName=name+'-driver',Runtime='python3.12',Handler='index.controller',
        Role=get('DriverRole'),Code={'ZipFile':source},MemorySize=256,Timeout=900,
        Environment={'Variables':dict(RAW=raw,PROCESSED=done,BUNDLES=json.dumps(hashes))})
    add('DriverAsync','Lambda::EventInvokeConfig',FunctionName={'Ref':'Driver'},Qualifier='$LATEST',
        MaximumRetryAttempts=0,MaximumEventAgeInSeconds=300)
    add('DriverPermission','Lambda::Permission',Action='lambda:InvokeFunction',FunctionName={'Ref':'Driver'},
        Principal='s3.amazonaws.com',SourceAccount={'Ref':'AWS::AccountId'},SourceArn=arn+raw)
    resources['Raw']['DependsOn']=['DriverPermission','TransformPermission']
    resources['Raw']['Properties']['NotificationConfiguration']['LambdaConfigurations'].append({
        'Event':'s3:ObjectCreated:*','Function':get('Driver'),
        'Filter':{'S3Key':{'Rules':[{'Name':'suffix','Value':'.go'}]}}})
    return stack


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('folder',type=Path)
    args=p.parse_args()
    tag=secrets.token_hex(8)
    body=json.dumps(package(args.folder,tag))
    if len(body.encode())>51200:
        raise ValueError('Template too large')
    filename=args.folder/('mystery-'+tag+'.json')
    filename.write_text(body)
    for marker in ('smoke.go','matrix.go'):
        (args.folder/marker).write_text('Approved Free Plan only')
    print(filename,len(body))
