import re
from urllib.parse import urlsplit
from annotated_types import Gt, Le
from typing import Optional, Annotated, Union, Literal, Any, Dict, List

from shlex import quote
from pydantic_core import CoreSchema, core_schema
from pydantic import BaseModel, Base64Str, StringConstraints, IPvAnyAddress, GetCoreSchemaHandler, AnyUrl, \
    root_validator, EmailStr, model_validator, DirectoryPath, Field, field_validator, ConfigDict, RootModel

from app.modules.service.haproxy_list_models import ListIdentity, ListContent

DomainName = Annotated[str, StringConstraints(pattern=r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")]
WildcardDomainName = Annotated[str, StringConstraints(pattern=r"^(?:[a-z0-9\*](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")]
SizeStr = Annotated[str, StringConstraints(pattern=r'^\d+\s*(b|kb|mb|gb|tb|B|KB|MB|GB|TB|m|M|g|G|k|K)$')]
TimeStr = Annotated[str, StringConstraints(pattern=r'^\d+\s*(M|w|d|h|m|s)$')]
PasswordString = Annotated[str, StringConstraints(min_length=12, max_length=128)]
LoginPasswordString = Annotated[str, StringConstraints(min_length=1, max_length=128)]


class EscapedString(str):
    pattern = re.compile(r'[&;|$`\r\n]')

    @staticmethod
    def display_value(value: str) -> str:
        """Undo a single layer of shell quoting when editing stored form values."""
        if value and value.startswith("'") and value.endswith("'"):
            original = value[1:-1].replace("""'"'"'""", "'")
            if quote(original) == value:
                return original
        return value

    @classmethod
    def validate(cls, field_value, info) -> str:
        if isinstance(field_value, str):
            if cls.pattern.search(field_value):
                raise ValueError('Unsafe characters are not allowed')
            if '..' in field_value:
                raise ValueError('nice try')
            if field_value == '':
                return field_value
            return quote(field_value.rstrip())
        return field_value

    @classmethod
    def __get_pydantic_core_schema__(
            cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:

        return core_schema.chain_schema(
            [
                core_schema.with_info_plain_validator_function(
                    function=cls.validate,
                )
            ]
        )


class BaseResponse(BaseModel):
    status: str = 'Ok'


class IdResponse(BaseResponse):
    id: int


class IdStrResponse(BaseResponse):
    id: str


class IdDataResponse(IdResponse):
    data: str


class IdDataStrResponse(IdStrResponse):
    data: str


class DataResponse(BaseModel):
    data: Union[list, dict]


class DataStrResponse(BaseModel):
    data: str


class ErrorResponse(BaseModel):
    status: str = 'failed'
    error: Union[str, list]


class UdpBackendConfig(BaseModel):
    backend_ip: Union[IPvAnyAddress, DomainName]
    port: Annotated[int, Gt(1), Le(65535)]
    weight: Annotated[int, Gt(0), Le(51)]


class UdpListenerRequest(BaseModel):
    name: EscapedString
    cluster_id: Optional[int] = None
    server_id: Optional[int] = None
    vip: Optional[str] = None
    port: Annotated[int, Gt(1), Le(65535)]
    group_id: int
    config: List[UdpBackendConfig]
    description: Optional[EscapedString] = None
    lb_algo: Literal['rr', 'wrr', 'lc', 'wlc', 'sh', 'dh', 'wlc', 'lblc']
    check_enabled: Optional[bool] = 1
    reconfigure: Optional[bool] = 0
    delay_loop: Optional[int] = 10
    delay_before_retry: Optional[int] = 10
    retry: Optional[int] = 3
    is_checker: Optional[bool] = 0


class UserPost(BaseModel):
    username: EscapedString
    password: PasswordString
    email: EscapedString
    enabled: Optional[bool] = 1
    group_id: Optional[int] = 0
    role_id: Annotated[int, Gt(0), Le(4)] = 4


class AdminUserPost(UserPost):
    """The admin form accepts a directory lookup instead of a local password."""

    password: Optional[PasswordString] = None
    ldap_login: Optional[Annotated[str, StringConstraints(min_length=1, max_length=255)]] = None

    @model_validator(mode='after')
    def validate_authentication(self):
        if bool(self.ldap_login) == bool(self.password):
            raise ValueError('Provide either a local password or an LDAP login')
        return self


class UserPut(BaseModel):
    username: EscapedString
    password: Optional[Union[PasswordString, Literal['']]] = ''
    email: EscapedString
    enabled: Optional[bool] = 1


class AddUserToGroup(BaseModel):
    role_id: Annotated[int, Gt(0), Le(4)]


class ServerRequest(BaseModel):
    model_config = ConfigDict(validate_default=True)
    hostname: EscapedString
    ip: Union[IPvAnyAddress, DomainName]
    enabled: Optional[bool] = 1
    type_ip: Optional[bool] = 0
    cred_id: int
    description: Optional[EscapedString] = None
    group_id: Optional[int] = None
    protected: Optional[bool] = 0
    master: Optional[int] = 0
    port: Annotated[int, Gt(1), Le(65535)] = 22
    haproxy: Optional[bool] = 0
    nginx: Optional[bool] = 0
    apache: Optional[bool] = 0
    firewall_enable: Optional[bool] = 0
    scan_server: Optional[bool] = 1
    corosync: bool = False
    ssh_host_key_confirmation: Optional[str] = Field(default=None, max_length=8192)


class SshHostKeyConfirmation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ssh_host_key_confirmation: Optional[str] = Field(default=None, max_length=8192)


class GroupQuery(BaseModel):
    group_id: Optional[int] = None
    recurse: Optional[bool] = False


class GroupRequest(BaseModel):
    name: EscapedString
    description: Optional[EscapedString] = None


class GroupDeploymentPolicyRequest(BaseModel):
    haproxy: Literal['both', 'change_center', 'direct']
    nginx: Literal['both', 'change_center', 'direct']
    apache: Literal['both', 'change_center', 'direct']
    keepalived: Literal['both', 'change_center', 'direct']


class CredRequest(BaseModel):
    name: EscapedString
    username: EscapedString
    password: Optional[EscapedString] = None
    key_enabled: Optional[bool] = 1
    group_id: Optional[int] = None
    shared: Optional[int] = 0


class CredUploadRequest(BaseModel):
    private_key: Union[Base64Str, str]
    passphrase: Optional[EscapedString] = None


class HAClusterServer(BaseModel):
    eth: EscapedString
    id: int
    master: Optional[bool] = 1


class HAClusterServersRequest(BaseModel):
    servers: List[HAClusterServer]


class HAClusterService(BaseModel):
    enabled: Optional[bool] = 0
    docker: Optional[bool] = 0
    container_engine: Optional[Literal['native', 'docker', 'podman']] = None


class HAClusterVIP(BaseModel):
    vrid: Optional[Annotated[int, Field(strict=True, ge=1, le=255)]] = None
    use_src: Optional[bool] = 1
    vip: IPvAnyAddress
    return_master: Optional[bool] = 1
    virt_server: Optional[bool] = 1
    servers: List[HAClusterServer]


class HAClusterRequest(BaseModel):
    vrid: Optional[Annotated[int, Field(strict=True, ge=1, le=255)]] = None
    name: EscapedString
    description: Optional[EscapedString] = None
    return_master: Optional[bool] = 1
    servers: Optional[List[HAClusterServer]] = None
    services: Dict[str, HAClusterService]
    syn_flood: Optional[bool] = 1
    use_src: Optional[bool] = 1
    vip: Optional[IPvAnyAddress] = None
    virt_server: Optional[bool] = 1
    reconfigure: Optional[bool] = 0


class ConfigFileNameQuery(BaseModel):
    file_path: Optional[str] = None
    version: Optional[str] = None


class VersionsForDelete(BaseModel):
    versions: List[str]


class ConfigRequest(BaseModel):
    action: Literal['save', 'test', 'reload', 'restart']
    file_path: Optional[str] = None
    config_local_path: Optional[str] = None
    config: str

    @root_validator(skip_on_failure=True)
    @classmethod
    def decode_config(cls, values):
        if 'config' in values:
            values['config'] = values['config'].encode('utf-8')
        return values


class LoginRequest(BaseModel):
    login: EscapedString
    password: LoginPasswordString


class ChannelRequest(BaseModel):
    token: EscapedString
    channel: EscapedString
    group_id: Optional[int] = None


class ServerInstall(BaseModel):
    id: int
    master: Optional[bool] = 0
    version: Optional[str] = None
    configure_haproxy_apt: bool = Field(default=False, strict=True)
    haproxy_apt_consent: Optional[str] = None


class ServiceInstall(BaseModel):
    cluster_id: Optional[int] = None
    servers: Optional[List[ServerInstall]] = None
    services: Optional[Dict[str, HAClusterService]] = None
    checker: Optional[bool] = 0
    metrics: Optional[bool] = 0
    auto_start: Optional[bool] = 0
    syn_flood: Optional[bool] = 0
    docker: Optional[bool] = 0
    container_engine: Optional[Literal['native', 'docker', 'podman']] = None


class Checker(BaseModel):
    checker: Optional[bool] = 0
    metrics: Optional[bool] = 0
    auto_start: Optional[bool] = 0
    telegram_id: Optional[int] = 0
    slack_id: Optional[int] = 0
    pd_id: Optional[int] = 0
    mm_id: Optional[int] = 0
    email: Optional[int] = 1
    service_alert: Optional[int] = 1
    backend_alert: Optional[int] = 1
    maxconn_alert: Optional[int] = 1


class SettingsRequest(BaseModel):
    param: EscapedString
    value: EscapedString


class BackupRequest(BaseModel):
    cred_id: int
    server_id: int
    rserver: Optional[Union[IPvAnyAddress, DomainName]] = None
    description: Optional[EscapedString] = None
    rpath: Optional[EscapedString] = None
    type: Literal['backup', 'synchronization'] = None
    time: Literal['hourly', 'daily', 'weekly', 'monthly'] = None


class S3BackupRequest(BaseModel):
    server_id: int
    s3_server: Optional[Union[IPvAnyAddress, AnyUrl]] = None
    bucket: EscapedString
    secret_key: Optional[EscapedString] = None
    access_key: Optional[EscapedString] = None
    time: Literal['hourly', 'daily', 'weekly', 'monthly'] = None
    description: Optional[EscapedString] = None


class GitBackupRequest(BaseModel):
    server_id: int
    service_id: int
    init: Optional[bool] = 0
    repo: Optional[EscapedString] = None
    branch: Optional[EscapedString] = 'main'
    time: Literal['reboot', 'yearly', 'annually', 'monthly', 'weekly', 'daily', 'hourly'] = 'weekly'
    cred_id: Optional[int] = None
    description: Optional[EscapedString] = None


class PortScannerRequest(BaseModel):
    enabled: Optional[bool] = 1
    history: Optional[bool] = 1
    notify: Optional[bool] = 1


class SSLCertUploadRequest(BaseModel):
    server_ip: Union[IPvAnyAddress, DomainName]
    name: str = Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
    cert: str = Field(min_length=1, max_length=1024 * 1024)
    cert_type: Literal['key', 'crt', 'pem'] = 'pem'


class SavedServerRequest(BaseModel):
    server: EscapedString
    description: Optional[EscapedString] = None


class LetsEncryptRequest(BaseModel):
    server_id: int = Field(gt=0)
    domains: List[str] = Field(min_length=1, max_length=100)
    email: Optional[EmailStr] = None
    type: Literal['standalone', 'route53', 'cloudflare', 'digitalocean', 'linode']
    api_key: Optional[str] = Field(default=None, max_length=4096)
    api_token: Optional[str] = Field(default=None, max_length=4096)
    description: Optional[str] = Field(default=None, max_length=255)
    dns_profile_id: Optional[int] = Field(default=None, gt=0)
    draft: bool = False

    @field_validator('domains')
    @classmethod
    def normalize_domains(cls, values):
        result = []
        for value in values:
            value = value.strip().lower().rstrip('.')
            wildcard = value.startswith('*.')
            name = value[2:] if wildcard else value
            name = name.encode('idna').decode('ascii')
            if len(name) > 253 or not re.fullmatch(
                r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', name
            ):
                raise ValueError('Invalid certificate domain')
            domain = ('*.' if wildcard else '') + name
            if domain not in result:
                result.append(domain)
        return result

    @field_validator('email', mode='before')
    @classmethod
    def optional_email(cls, value):
        return value or None

    @field_validator('api_key', 'api_token')
    @classmethod
    def single_line_secret(cls, value):
        if value is not None and any(c in value for c in '\r\n\x00'):
            raise ValueError('Credentials must be a single line')
        return value

    @model_validator(mode='after')
    def standalone_requirements(self):
        if self.type == 'standalone':
            if not self.email:
                raise ValueError('Email is required for standalone')
            if any(domain.startswith('*.') for domain in self.domains):
                raise ValueError('Wildcard certificates require a DNS provider')
        return self


class LetsEncryptActionRequest(BaseModel):
    action: Literal['renew', 'test', 'retry', 'preflight', 'issue']


class LetsEncryptDnsProfileRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    provider: Literal['route53', 'cloudflare', 'digitalocean', 'linode']
    api_key: Optional[str] = Field(default=None, max_length=4096)
    api_token: Optional[str] = Field(default=None, max_length=4096)
    propagation_seconds: int = Field(default=60, ge=10, le=3600)

    @field_validator('name')
    @classmethod
    def profile_name(cls, value):
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError('Profile name must contain printable characters')
        return value

    @field_validator('api_key', 'api_token')
    @classmethod
    def single_line_secret(cls, value):
        return LetsEncryptRequest.single_line_secret(value)


class LetsEncryptDeleteRequest(BaseModel):
    server_id: int
    domains: List[WildcardDomainName]
    email: Optional[str] = None
    type: Literal['standalone', 'route53', 'cloudflare', 'digitalocean', 'linode']
    api_key: Optional[EscapedString] = None
    api_token: EscapedString
    description: Optional[EscapedString] = None


class HaproxyStatsTableQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    table: str | None = Field(default=None, min_length=1, max_length=256, pattern=r'^[A-Za-z0-9_.:/-]+$')


class HaproxyStatsTableChange(HaproxyStatsTableQuery):
    model_config = ConfigDict(extra='forbid', strict=True)

    table: str = Field(min_length=1, max_length=256, pattern=r'^[A-Za-z0-9_.:/-]+$')
    action: Literal['delete', 'clear']
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    row_key: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    pid: int = Field(gt=0)
    uptime: int = Field(ge=0)

    @model_validator(mode='after')
    def entry_required_for_delete(self):
        if (self.action == 'delete') != (self.row_key is not None):
            raise ValueError('Only deletion of an entry requires a row key')
        return self


class HaproxyStatsSessionQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    session_id: str = Field(pattern=r'^0x[0-9a-fA-F]{1,16}$')
    row_key: str = Field(pattern=r'^[a-f0-9]{64}$')
    pid: int = Field(gt=0)
    uptime: int = Field(ge=0)


class HaproxyStatsSessionDelete(HaproxyStatsSessionQuery):
    model_config = ConfigDict(extra='forbid', strict=True)

    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


class HaproxyStatsMaxconnChange(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    value: int = Field(ge=1, le=2147483647)
    pid: int = Field(gt=0)
    uptime: int = Field(ge=0)
    targets: List[str]


class HaproxyStatsGlobalMaxconn(HaproxyStatsMaxconnChange):
    scope: Literal['global']
    row_key: None


class HaproxyStatsFrontendMaxconn(HaproxyStatsMaxconnChange):
    scope: Literal['frontend']
    row_key: str = Field(min_length=1, max_length=2048)


class HaproxyStatsServerMaxconn(HaproxyStatsMaxconnChange):
    scope: Literal['server']
    row_key: str = Field(min_length=1, max_length=2048)
    value: int = Field(ge=0, le=2147483647)


class HaproxyStatsMaxconnRequest(RootModel[Annotated[
    Union[HaproxyStatsGlobalMaxconn, HaproxyStatsFrontendMaxconn, HaproxyStatsServerMaxconn],
    Field(discriminator='scope')
]]):
    pass


class HaproxyStatsServerQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    action: Literal['add', 'edit', 'delete']
    row_key: str = Field(min_length=1, max_length=2048)
    pid: int = Field(gt=0)
    uptime: int = Field(ge=0)


class HaproxyStatsServerValue(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    address: IPvAnyAddress
    port: int = Field(ge=1, le=65535)

    @field_validator('address', mode='before')
    @classmethod
    def literal_ip_address(cls, value):
        # IPvAnyAddress also accepts integers and IPv6 scopes; the CLI takes a plain IP string.
        if not isinstance(value, str) or '%' in value:
            raise ValueError('A plain IPv4 or IPv6 address string is required')
        return value


class HaproxyStatsServerAddValue(HaproxyStatsServerValue):
    name: str = Field(pattern=r'^[A-Za-z0-9_.:-]+$', max_length=255)
    check: bool
    check_port: int = Field(ge=1, le=65535)


class HaproxyStatsServerChange(HaproxyStatsServerQuery):
    model_config = ConfigDict(extra='forbid', strict=True)

    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    targets: List[str]


class HaproxyStatsServerAdd(HaproxyStatsServerChange):
    action: Literal['add']
    value: HaproxyStatsServerAddValue


class HaproxyStatsServerEdit(HaproxyStatsServerChange):
    action: Literal['edit']
    value: HaproxyStatsServerValue


class HaproxyStatsServerDelete(HaproxyStatsServerChange):
    action: Literal['delete']
    value: None


class HaproxyStatsServerRequest(RootModel[Annotated[
    Union[HaproxyStatsServerAdd, HaproxyStatsServerEdit, HaproxyStatsServerDelete], Field(discriminator='action')
]]):
    pass


class HaproxyBinds(BaseModel):
    ip: Optional[str] = None
    port: Annotated[int, Gt(1), Le(65535)]


class HaproxyHeaders(BaseModel):
    path: Literal['http-request', 'http-response']
    name: str
    method: Literal['add-header', 'set-header', 'del-header', 'replace-header', 'pass-header']
    value: Optional[str] = None


class HaproxyAcls(BaseModel):
    acl_if: int
    acl_then: int
    acl_then_value: Optional[str] = None
    acl_value: str


class HaproxyBackendServer(BaseModel):
    name: Optional[Annotated[str, Field(pattern=r'^[A-Za-z0-9_.:-]+$', max_length=255)]] = None
    server: Union[IPvAnyAddress, DomainName]
    check_enabled: Optional[bool] = None
    port: Annotated[int, Gt(0), Le(65535)]
    port_check: Annotated[int, Gt(0), Le(65535)]
    maxconn: Optional[int] = 2000
    send_proxy: Optional[bool] = 0
    backup: Optional[bool] = 0

    @model_validator(mode='before')
    @classmethod
    def int_cannot_be_empty(cls, values):
        if 'port' in values:
            if values['port'] == '':
                raise ValueError('Port cannot be empty')
        if 'port_check' in values:
            if values['port_check'] == '':
                raise ValueError('Port check cannot be empty')
        if 'maxconn' in values:
            if values['maxconn'] == '':
                raise ValueError('Maxconn cannot be empty')
        return values


class HaproxyCookie(BaseModel):
    dynamic: str
    dynamic_key: str
    domain: Optional[str] = None
    name: Optional[str] = None
    nocache: Optional[str] = None
    postonly: Optional[str] = None
    prefix: Optional[str] = None
    rewrite: Optional[str] = None


class HaproxyHealthCheck(BaseModel):
    check: str
    domain: Optional[str] = None
    path: str


class HaproxySSL(BaseModel):
    cert: str
    ssl_check_backend: Optional[bool] = 1
    # Existing requests with an SSL block enabled TLS on both legs.
    backend_tls: bool = True


class HaproxyServersCheck(BaseModel):
    check_enabled: Optional[bool] = 1
    fall: Optional[int] = 5
    rise: Optional[int] = 2
    inter: Optional[int] = 2000


class HaproxyServersTemplate(BaseModel):
    prefix: Union[Annotated[str, Field(pattern=r'^[A-Za-z0-9_.:-]+$')], int]
    count: Annotated[int, Gt(0)]
    servers: Union[IPvAnyAddress, DomainName]
    port: Annotated[int, Gt(1), Le(65535)]


class HaproxyCircuitBreaking(BaseModel):
    observe: Literal['layer7', 'layer4']
    error_limit: int
    on_error: Literal['mark-down', 'fastinter', 'fail-check', 'sudden-death']


class HaproxyConfigRequest(BaseModel):
    balance: Optional[Literal[
        'roundrobin', 'source', 'leastconn', 'first', 'rdp-cookie', 'uri', 'uri whole', 'static-rr', 'url_param userid'
    ]] = None
    mode: Literal['tcp', 'http', 'log'] = 'http'
    type: Literal['listen', 'frontend', 'backend']
    name: EscapedString
    option: Optional[str] = None
    maxconn: Optional[int] = 2000
    waf: Optional[bool] = False
    binds: Optional[List[HaproxyBinds]] = None
    headers: Optional[List[HaproxyHeaders]] = None
    acls: Optional[List[HaproxyAcls]] = None
    backend_servers: Optional[List[HaproxyBackendServer]] = None
    servers_template: Optional[HaproxyServersTemplate] = None
    blacklist: Optional[str] = ''
    whitelist: Optional[str] = ''
    ssl: Optional[HaproxySSL] = None
    cache: Optional[bool] = False
    compression: Optional[bool] = False
    cookie: Optional[HaproxyCookie] = None
    health_check: Optional[HaproxyHealthCheck] = None
    servers_check: Optional[HaproxyServersCheck] = None
    ssl_offloading: Optional[bool] = False
    redispatch: Optional[bool] = False
    forward_for: Optional[bool] = False
    slow_attack: Optional[bool] = False
    ddos: Optional[bool] = False
    antibot: Optional[bool] = False
    backends: Optional[str] = None
    circuit_breaking: Optional[HaproxyCircuitBreaking] = None
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = "save"
    http2: Optional[bool] = False


class HaproxyUserListUser(BaseModel):
    user: str
    password: str
    group: Optional[str] = ''


class HaproxyUserListRequest(BaseModel):
    name: EscapedString
    type: Literal['userlist']
    userlist_users: Optional[List[HaproxyUserListUser]] = ''
    userlist_groups: Optional[List[str]] = ''
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = "save"


class HaproxyPeers(BaseModel):
    name: str
    ip: Union[IPvAnyAddress, DomainName]
    port: Annotated[int, Gt(1), Le(65535)]


class HaproxyPeersRequest(BaseModel):
    name: EscapedString
    type: Literal['peers']
    peers: List[HaproxyPeers]
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = "save"


class GenerateConfigRequest(BaseModel):
    generate: Optional[bool] = 0


class HaproxyGlobalRequest(BaseModel):
    log: Optional[List[str]] = ['127.0.0.1 local', '127.0.0.1 local1 notice']
    chroot: Optional[str] = '/var/lib/haproxy'
    pidfile: Optional[str] = '/var/run/haproxy.pid'
    maxconn: Optional[int] = 5000
    user: Optional[str] = 'haproxy'
    group: Optional[str] = 'haproxy'
    daemon: Optional[bool] = 1
    socket: Optional[List[str]] = ['*:1999 level admin', '/var/run/haproxy.sock mode 600 level admin', '/var/lib/haproxy/stats']
    type: Optional[Literal['global']] = 'global'
    option: Optional[str] = ''
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = "save"


class HaproxyDefaultsTimeout(BaseModel):
    http_request: Optional[int] = 10
    queue: Optional[int] = 60
    connect: Optional[int] = 10
    client: Optional[int] = 60
    server: Optional[int] = 60
    check: Optional[int] = 10
    http_keep_alive: Optional[int] = 10


class HaproxyDefaultsRequest(BaseModel):
    log: Optional[str] = 'global'
    retries: Optional[int] = 3
    timeout: Optional[HaproxyDefaultsTimeout] = HaproxyDefaultsTimeout().model_dump(mode='json')
    option: Optional[str] = ''
    maxconn: Optional[int] = 5000
    type: Optional[Literal['defaults']] = 'defaults'
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = "save"


class NettoolsRequest(BaseModel):
    server_from: Optional[EscapedString] = None
    server_to: Optional[Union[IPvAnyAddress, DomainName]] = None
    port: Optional[Annotated[int, Gt(1), Le(65535)]] = None
    action: Optional[Literal['ping', 'trace']] = None
    dns_name: Optional[DomainName] = None
    record_type: Optional[Literal['a', 'aaaa', 'caa', 'cname', 'mx', 'ns', 'ptr', 'sao', 'src', 'txt']] = None
    ip: Optional[IPvAnyAddress] = None
    netmask: Optional[int] = None


class ListRequest(ListIdentity, ListContent):
    server_ip: Optional[Union[IPvAnyAddress, DomainName]] = None
    action: Optional[Literal['reload', 'restart', 'save']] = None
    group_id: Optional[int] = None


class IpRequest(BaseModel):
    ip: Union[IPvAnyAddress, DomainName]


class NginxBackendServer(BaseModel):
    server: Union[IPvAnyAddress, DomainName]
    port: Annotated[int, Gt(1), Le(65535)]
    max_fails: int
    fail_timeout: int


    @model_validator(mode='before')
    @classmethod
    def int_cannot_be_empty(cls, values):
        if 'port' in values:
            if values['port'] == '':
                raise ValueError('Port cannot be empty')
        if 'max_fails' in values:
            if values['max_fails'] == '':
                raise ValueError('max_fails cannot be empty')
        if 'fail_timeout' in values:
            if values['fail_timeout'] == '':
                raise ValueError('fail_timeout cannot be empty')
        return values


class NginxUpstreamRequest(BaseModel):
    name: EscapedString
    balance: Optional[Literal['ip_hash', 'least_conn', 'random', 'round_robin']]
    keepalive: Optional[int] = 32
    backend_servers: List[NginxBackendServer]
    type: Literal['upstream'] = 'upstream'
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = "save"

    @model_validator(mode='before')
    @classmethod
    def backend_server_cannot_be_empty(cls, values):
        if 'backend_servers' in values:
            if len(values['backend_servers']) == 0:
                raise ValueError('Backend servers cannot be empty')
        return values


class NginxHeaders(BaseModel):
    path: Literal['proxy-header', 'header']
    name: str
    method: Literal['add', 'hide']
    value: Optional[str] = None


class NginxHeaderRequest(BaseModel):
    action: Optional[Literal['add_header', 'proxy_set_header', 'proxy_hide_header']] = None
    name: Optional[str] = None
    value: Optional[str] = None


class NginxProxyPassCache(BaseModel):
    enabled: bool = True
    name: str
    path: DirectoryPath
    size: SizeStr
    inactive: TimeStr
    levels: str


class NginxLocationRequest(BaseModel):
    location: str = '/'
    proxy_connect_timeout: Optional[int] = 60
    proxy_read_timeout: Optional[int] = 60
    proxy_send_timeout: Optional[int] = 60
    headers: Optional[List[NginxHeaderRequest]] = None
    upstream: str
    websocket: Optional[bool] = False
    cache: Optional[NginxProxyPassCache] = None

    @model_validator(mode='before')
    @classmethod
    def location_cannot_be_empty(cls, values):
        if 'location' in values:
            if values['location'] == '':
                raise ValueError('Location cannot be empty')
            if not values['location'].startswith('/'):
                raise ValueError('Location must start with /')
        return values

    @model_validator(mode='before')
    @classmethod
    def upstream_cannot_be_empty(cls, values):
        if 'upstream' in values:
            if values['upstream'] == '':
                raise ValueError('Upstream cannot be empty')
        return values


class NginxProxyPassSecurity(BaseModel):
    security_headers: bool = False
    hide_server_tokens: bool = False
    hide_backend_headers: bool = False


class NginxProxyPassRequest(BaseModel):
    locations: List[NginxLocationRequest]
    name: Union[IPvAnyAddress, DomainName]
    name_aliases: List[Union[IPvAnyAddress, DomainName]] = None
    port: Annotated[int, Gt(1), Le(65535)]
    type: Literal['proxy_pass'] = 'proxy_pass'
    scheme: Literal['http', 'https'] = 'http'
    ssl_crt: Optional[str] = None
    ssl_key: Optional[str] = None
    ssl_offloading: Optional[bool] = False
    hsts: Optional[bool] = False
    http2: Optional[bool] = False
    action: Optional[Literal['save', 'test', 'reload', 'restart']] = 'reload'
    compression: bool = False
    compression_level: Annotated[int, Gt(0), Le(10)] = 6
    compression_min_length: Optional[int] = 1024
    compression_types: Optional[str] = 'text/plain text/css application/json application/javascript text/xml'
    security: Optional[NginxProxyPassSecurity]


ToolEngine = Literal['native', 'docker', 'podman']


class ToolActionRequest(BaseModel):
    """Require the selected host (null for local) and the observed runtime."""

    model_config = ConfigDict(extra='forbid')
    component: Literal['checker', 'metrics', 'portscanner', 'socket', 'keep_alive']
    engine: ToolEngine
    server_id: int | None = Field(strict=True, gt=0)


class ToolInstallRequest(ToolActionRequest):
    """Installation choices; host identity and credentials stay in Server/Cred."""

    engine: ToolEngine = 'native'
    version: str = Field(default='', max_length=64)
    server_id: int | None = Field(default=None, strict=True, gt=0)
    database_url: str = Field(default='', max_length=2048)
    socket_port: int = Field(default=8765, strict=True, ge=1, le=65535)

    @field_validator('database_url')
    @classmethod
    def plain_value(cls, value):
        if any(ord(char) < 32 for char in value):
            raise ValueError('Control characters are not allowed')
        value = value.strip()
        parsed = urlsplit(value)
        if value and (parsed.scheme not in ('mysql', 'mysql+pymysql') or not parsed.hostname):
            raise ValueError('Use a MySQL database URL')
        return value
