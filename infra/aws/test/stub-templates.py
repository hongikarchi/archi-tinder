"""Templates for moto: the parameters, outputs and exports of the real ones around a few plain buckets.

moto does not know Secrets Manager secrets or VPC origins in CloudFormation. So it can show that archi.sh works, not that the
templates do; cfn-lint checks those.   python stub-templates.py FOLDER_WITH_THE_REAL_ONES (overwrites them: give a copy)
"""
import re
import sys

BUCKET = '  {0}: {{Type: AWS::S3::Bucket, Properties: {{BucketName: {1}}}}}\n'
RESOURCES = {'network': [('Stub', 'stub-network')], 'data': [('Avatars', 'archi-avatars-0123456789ab'), ('Works', 'archi-works-0123456789ab')],
             'server': [('Tools', 'stub-tools')], 'web': [('SiteFiles', 'stub-site')]}
VALUES = {'Suffix': '0123456789ab', 'Zones': 'a c', 'Nat': "'no'", 'ServerId': 'i-0123456789abcdef0', 'ToolsBucket': 'stub-tools', 'SiteBucket': 'stub-site',
          'AvatarsBucket': 'archi-avatars-0123456789ab', 'WorksBucket': 'archi-works-0123456789ab', 'SiteId': 'E1', 'DatabaseAddress': 'db.example.com', 'DatabaseId': 'stub-database',
          'SiteAddress': 'https://site.example.com', 'PicturesAddress': 'https://pictures.example.com', 'VpcId': 'vpc-0123456789abcdef0'}
for part, buckets in RESOURCES.items():
    path = f'{sys.argv[1]}/{part}.yaml'
    with open(path, encoding='utf-8') as f:
        text = f.read()
    head = re.sub(r'AWS::EC2::(AvailabilityZone::Name|Image::Id)', 'String', text[:min(text.index('\nResources:'), text.index('\nConditions:'))])
    names = re.findall(r'^  (\w+):', text[text.index('\nOutputs:'):], re.M)
    if part == 'data':
        repo = '  Images: {Type: AWS::ECR::Repository, Properties: {RepositoryName: archi-tinder-api}}\n'
    else:
        repo = ''
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(head + '\nResources:\n' + ''.join(BUCKET.format(*b) for b in buckets) + repo
                + 'Outputs:\n' + ''.join(f'  {n}: {{Value: {VALUES.get(n, "stub")}}}\n' for n in names))
