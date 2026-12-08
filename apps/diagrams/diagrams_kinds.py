"""Diagrams: the element types of infrastructure, C4 and UML diagrams, and how draw.io knows them.

A box can be of a type: `web1 [server]`, `Customer [person]`, `Animal [class]`, `Pay [use case]`. In a diagram the
type is kept as the box's shape, "@" and its name (`@server`, `@c4.person`, `@uml.class`). This file has:

- TYPES: every type, the words that name it (English and Spanish), and the kind of diagram it belongs to;
- TIER: for infrastructure, where a type stands from the outside in (internet, edge, DMZ, application, data);
- draw.io's styles for each type. Every stencil name was checked on 8 Dec 2026 against draw.io's own sidebar
  sources (github.com/jgraph/drawio, src/main/webapp/js/diagramly/sidebar/Sidebar-Network.js, Sidebar-C4.js,
  Sidebar-AWS4.js, Sidebar-Azure2.js and js/grapheditor/Sidebar.js); VERIFIED lists them, and a test checks that no
  style uses a stencil outside it. A type with no stencil of its own is a labelled box (style FALLBACK).
"""
import re
import unicodedata


def fold(text):
    t = unicodedata.normalize("NFKD", str(text).casefold())
    return " ".join("".join(c for c in t if not unicodedata.combining(c)).split())


# type: (kind, [words]). Words are folded (no accents, lower case).
TYPES = {
    # infrastructure
    "server": ("infrastructure", ["server", "servidor", "host", "app server", "application server",
                                  "servidor de aplicaciones", "api server"]),
    "vm": ("infrastructure", ["vm", "virtual machine", "maquina virtual", "virtual server", "servidor virtual"]),
    "container": ("infrastructure", ["docker", "pod", "contenedor", "docker container", "k8s pod"]),
    "database": ("infrastructure", ["database", "db", "base de datos", "bd", "bbdd", "sql"]),
    "storage": ("infrastructure", ["storage", "disk", "disco", "almacenamiento", "nas", "san", "bucket", "s3",
                                   "file storage", "almacen"]),
    "loadbalancer": ("infrastructure", ["load balancer", "balancer", "lb", "balanceador", "balanceador de carga"]),
    "firewall": ("infrastructure", ["firewall", "fw", "cortafuegos", "waf"]),
    "router": ("infrastructure", ["router", "enrutador", "encaminador", "gateway", "pasarela"]),
    "switch": ("infrastructure", ["switch", "conmutador"]),
    "internet": ("infrastructure", ["internet", "cloud", "nube", "wan"]),
    "user": ("infrastructure", ["user", "users", "usuario", "usuarios", "client", "cliente", "clients", "people"]),
    "laptop": ("infrastructure", ["laptop", "pc", "computer", "desktop", "workstation", "portatil", "ordenador",
                                  "computadora", "puesto"]),
    "phone": ("infrastructure", ["phone", "mobile", "smartphone", "tablet", "telefono", "movil", "celular"]),
    "dns": ("infrastructure", ["dns", "dns server", "servidor dns"]),
    "mail": ("infrastructure", ["mail server", "mail", "email", "smtp", "correo", "servidor de correo"]),
    "web": ("infrastructure", ["web server", "web", "servidor web", "nginx", "apache"]),
    "queue": ("infrastructure", ["queue", "message queue", "cola", "cola de mensajes", "kafka", "rabbitmq", "mq",
                                 "broker"]),
    "cache": ("infrastructure", ["cache", "redis", "memcached"]),
    "backup": ("infrastructure", ["backup", "backup server", "copia de seguridad", "copias de seguridad", "respaldo",
                                  "servidor de backup", "servidor de copias"]),
    "vpn": ("infrastructure", ["vpn", "vpn gateway", "pasarela vpn"]),
    # C4
    "c4.person": ("c4", ["person", "persona", "actor c4"]),
    "c4.external_person": ("c4", ["external person", "persona externa"]),
    "c4.system": ("c4", ["system", "software system", "sistema", "sistema software"]),
    "c4.external_system": ("c4", ["external system", "external", "sistema externo", "externo"]),
    "c4.container": ("c4", ["container", "c4 container", "app", "application", "aplicacion", "web app",
                            "single page application", "spa", "api", "microservice", "microservicio"]),
    "c4.database": ("c4", ["database container", "container database", "datastore", "data store",
                           "contenedor de datos", "almacen de datos"]),
    "c4.component": ("c4", ["component c4", "c4 component"]),
    # UML
    "uml.class": ("class", ["class", "clase"]),
    "uml.interface": ("class", ["interface", "interfaz"]),
    "uml.abstract": ("class", ["abstract class", "abstract", "clase abstracta", "abstracta"]),
    "uml.enum": ("class", ["enum", "enumeration", "enumeracion"]),
    "uml.actor": ("usecase", ["actor", "uml actor"]),
    "uml.usecase": ("usecase", ["use case", "usecase", "caso de uso", "caso"]),
    "uml.state": ("state", ["state", "estado"]),
    "uml.initial": ("state", ["initial", "inicial", "start state", "estado inicial"]),
    "uml.final": ("state", ["final", "end state", "estado final"]),
    "uml.action": ("activity", ["action", "activity", "accion", "actividad", "task", "tarea"]),
    "uml.decision": ("activity", ["decision node", "nodo de decision"]),
    "uml.merge": ("activity", ["merge", "fusion", "union"]),
    "uml.fork": ("activity", ["fork", "bifurcacion", "division"]),
    "uml.join": ("activity", ["join", "sincronizacion", "reunion"]),
    "uml.component": ("component", ["component", "componente", "module", "modulo"]),
    "uml.node": ("component", ["node", "nodo", "device", "dispositivo", "execution environment"]),
    "uml.artifact": ("component", ["artifact", "artefacto", "jar", "war", "file", "fichero", "archivo"]),
}
WORD_TYPE = {}
for _t, (_k, _ws) in TYPES.items():
    for _w in _ws:
        WORD_TYPE.setdefault(_w, _t)
# what a type is called when a description is written back (the first word)
TYPE_NAME = {t: ws[0] for t, (_, ws) in TYPES.items()}
TYPE_NAME.update({"container": "container", "c4.component": "component", "c4.database": "database container",
                  "c4.container": "container",
                  "uml.actor": "actor", "uml.class": "class"})
KIND_OF_TYPE = {t: k for t, (k, _) in TYPES.items()}

# words of one kind's type read for another's: in a C4 diagram a 'component' is C4's, a 'database' is a database
# container; in a class diagram 'abstract' is a class; elsewhere what TYPES says
BY_KIND = {
    "c4": {"component": "c4.component", "database": "c4.database", "db": "c4.database", "base de datos": "c4.database",
           "componente": "c4.component", "container": "c4.container", "contenedor": "c4.container",
           "actor": "c4.person", "user": "c4.person", "usuario": "c4.person", "web": "c4.container"},
    "component": {"database": "uml.artifact", "server": "uml.node", "servidor": "uml.node"},
    "activity": {"decision": "uml.decision", "start": "uml.initial", "end": "uml.final", "inicio": "uml.initial",
                 "fin": "uml.final"},
    "state": {"start": "uml.initial", "end": "uml.final", "inicio": "uml.initial", "fin": "uml.final"},
    "usecase": {"user": "uml.actor", "usuario": "uml.actor", "person": "uml.actor", "persona": "uml.actor"},
    "infrastructure": {"container": "container", "contenedor": "container", "app": "server", "api": "server",
                       "application": "server", "node": "server", "nodo": "server", "system": "server",
                       "sistema": "server", "person": "user", "persona": "user", "actor": "user"},
}


def type_of(word, kind=None):
    """The type a word names ('Servidor web' -> 'web'), for the diagram's kind when given; None if none."""
    w = fold(word).strip(" .:")
    if not w:
        return None
    if kind in BY_KIND and w in BY_KIND[kind]:
        return BY_KIND[kind][w]
    return WORD_TYPE.get(w)


# Kinds of groups: what a group's word says it is (a zone, a boundary, a lane, a deployment node, a system)
GROUP_KINDS = {
    "zone": ["zone", "zona", "network", "subnet", "subred", "dmz", "vlan", "vpc", "region", "datacenter",
             "data center", "datacentre", "centro de datos", "cpd", "site", "sede", "lan", "segment", "segmento",
             "cloud", "nube", "aws", "azure", "on premise", "on-premise", "office", "oficina"],
    "boundary": ["boundary", "system boundary", "container boundary", "frontera", "limite", "enterprise boundary"],
    "lane": ["lane", "swimlane", "carril", "calle", "partition", "particion"],
    "system": ["system", "sistema", "rectangle"],
    "node": ["node", "nodo", "device", "dispositivo", "execution environment", "server", "servidor",
             "deployment node", "deployment node l", "deployment node r", "node l", "node r"],
    "package": ["package", "paquete", "namespace"],
}
GROUP_WORD = {}
for _g, _ws in GROUP_KINDS.items():
    for _w in _ws:
        GROUP_WORD.setdefault(_w, _g)

# Infrastructure: from the outside in, left to right
TIER = {"user": 0, "laptop": 0, "phone": 0, "internet": 1, "dns": 1, "vpn": 2, "firewall": 2, "router": 2,
        "switch": 3, "loadbalancer": 3, "web": 4, "server": 5, "vm": 5, "container": 5, "mail": 5, "queue": 6,
        "cache": 6, "database": 7, "storage": 7, "backup": 8}

# --- draw.io ----------------------------------------------------------------------------------

VERIFIED = {
    # Sidebar-Network.js (shape=mxgraph.networks.<name>)
    "networks": {"server", "virtual_server", "storage", "load_balancer", "firewall", "router", "switch", "cloud",
                 "users", "user_male", "laptop", "pc", "mobile", "mail_server", "web_server", "tape_storage",
                 "secured", "proxy_server", "server_storage", "nas_filer"},
    # Sidebar-AWS4.js (resourceIcon;resIcon=mxgraph.aws4.<name>)
    "aws4": {"ec2", "rds", "elastic_load_balancing", "route_53", "elasticache", "sqs", "dynamodb", "network_firewall",
             "backup", "ecs", "simple_email_service", "aurora", "s3", "cloudfront", "lambda", "group_vpc2",
             "group_aws_cloud_alt", "group_region", "group_security_group", "group_corporate_data_center",
             "group_on_premise", "group", "resourceIcon"},
    # Sidebar-Azure2.js (image=img/lib/azure2/<folder>/<name>.svg)
    "azure2": {"compute/Virtual_Machine.svg", "databases/SQL_Database.svg", "databases/Cache_Redis.svg",
               "networking/Load_Balancers.svg", "networking/Firewalls.svg", "networking/DNS_Zones.svg",
               "networking/Virtual_Network_Gateways.svg", "storage/Storage_Accounts.svg", "identity/Users.svg",
               "integration/Service_Bus.svg", "app_services/App_Services.svg", "compute/Container_Instances.svg",
               "management_governance/Recovery_Services_Vaults.svg"},
    # Sidebar-C4.js
    "c4": {"person2"},
    # Sidebar.js (the general and UML palettes)
    "shapes": {"cylinder3", "umlActor", "umlLifeline", "umlFrame", "endState", "startState", "module", "swimlane",
               "component", "cube", "note",
               "line", "folder", "hexagon"},
}

NET = ("html=1;outlineConnect=0;fillColor=#CCCCCC;strokeColor=#6881B3;gradientColor=none;gradientDirection=north;"
       "strokeWidth=2;fontColor=#1a1a1a;verticalAlign=top;verticalLabelPosition=bottom;labelPosition=center;"
       "align=center;shape=mxgraph.networks.")
NETWORK_STENCIL = {"server": "server", "vm": "virtual_server", "storage": "storage", "loadbalancer": "load_balancer",
                   "firewall": "firewall", "router": "router", "switch": "switch", "internet": "cloud",
                   "user": "user_male", "laptop": "laptop", "phone": "mobile", "mail": "mail_server",
                   "web": "web_server", "backup": "tape_storage", "vpn": "secured", "dns": "server",
                   "cache": "server_storage"}
AWS = ("sketch=0;outlineConnect=0;fontColor=#232F3E;gradientColor=none;fillColor=#232F3E;strokeColor=none;dashed=0;"
       "verticalLabelPosition=bottom;verticalAlign=top;align=center;html=1;fontSize=12;fontStyle=0;aspect=fixed;"
       "shape=mxgraph.aws4.resourceIcon;resIcon=mxgraph.aws4.")
AWS_STENCIL = {"server": "ec2", "vm": "ec2", "web": "ec2", "container": "ecs", "database": "rds",
               "loadbalancer": "elastic_load_balancing", "dns": "route_53", "cache": "elasticache", "queue": "sqs",
               "firewall": "network_firewall", "backup": "backup", "mail": "simple_email_service",
               "storage": "s3"}
AZURE = ("image;aspect=fixed;html=1;align=center;fontSize=12;verticalLabelPosition=bottom;verticalAlign=top;"
         "image=img/lib/azure2/")
AZURE_STENCIL = {"server": "compute/Virtual_Machine.svg", "vm": "compute/Virtual_Machine.svg",
                 "web": "app_services/App_Services.svg", "container": "compute/Container_Instances.svg",
                 "database": "databases/SQL_Database.svg", "cache": "databases/Cache_Redis.svg",
                 "loadbalancer": "networking/Load_Balancers.svg", "firewall": "networking/Firewalls.svg",
                 "dns": "networking/DNS_Zones.svg", "vpn": "networking/Virtual_Network_Gateways.svg",
                 "storage": "storage/Storage_Accounts.svg", "user": "identity/Users.svg",
                 "queue": "integration/Service_Bus.svg", "backup": "management_governance/Recovery_Services_Vaults.svg"}
FALLBACK = "rounded=1;absoluteArcSize=1;arcSize=8;whiteSpace=wrap;html=1;fillColor=#f5f5f5;strokeColor=#666666;"

C4_STYLE = {   # from Sidebar-C4.js, word for word but the label placeholders
    "c4.person": ("html=1;fontSize=11;dashed=0;whiteSpace=wrap;fillColor=#083F75;strokeColor=#06315C;fontColor=#ffffff;"
                  "shape=mxgraph.c4.person2;align=center;metaEdit=1;points=[[0.5,0,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],"
                  "[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0]];resizable=0;"),
    "c4.external_person": ("html=1;fontSize=11;dashed=0;whiteSpace=wrap;fillColor=#6C6477;strokeColor=#4D4D4D;"
                           "fontColor=#ffffff;shape=mxgraph.c4.person2;align=center;metaEdit=1;points=[[0.5,0,0],"
                           "[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0]];resizable=0;"),
    "c4.system": ("rounded=1;whiteSpace=wrap;html=1;labelBackgroundColor=none;fillColor=#1061B0;fontColor=#ffffff;"
                  "align=center;arcSize=10;strokeColor=#0D5091;metaEdit=1;resizable=0;roundedPerimeter=1;"),
    "c4.external_system": ("rounded=1;whiteSpace=wrap;html=1;labelBackgroundColor=none;fillColor=#8C8496;"
                           "fontColor=#ffffff;align=center;arcSize=10;strokeColor=#736782;metaEdit=1;resizable=0;"
                           "roundedPerimeter=1;"),
    "c4.container": ("rounded=1;whiteSpace=wrap;html=1;fontSize=11;labelBackgroundColor=none;fillColor=#23A2D9;"
                     "fontColor=#ffffff;align=center;arcSize=10;strokeColor=#0E7DAD;metaEdit=1;resizable=0;"
                     "roundedPerimeter=1;"),
    "c4.database": ("shape=cylinder3;size=15;whiteSpace=wrap;html=1;boundedLbl=1;rounded=0;labelBackgroundColor=none;"
                    "fillColor=#23A2D9;fontSize=12;fontColor=#ffffff;align=center;strokeColor=#0E7DAD;metaEdit=1;"
                    "points=[[0.5,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.5,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];"
                    "resizable=0;"),
    "c4.component": ("rounded=1;whiteSpace=wrap;html=1;labelBackgroundColor=none;fillColor=#63BEF2;fontColor=#ffffff;"
                     "align=center;arcSize=6;strokeColor=#2086C9;metaEdit=1;resizable=0;roundedPerimeter=1;"),
}
C4_BOUNDARY = ("rounded=1;fontSize=11;whiteSpace=wrap;html=1;dashed=1;arcSize=20;fillColor=none;strokeColor=#666666;"
               "fontColor=#333333;labelBackgroundColor=none;align=left;verticalAlign=bottom;labelBorderColor=none;"
               "spacingTop=0;spacing=10;dashPattern=8 4;metaEdit=1;rotatable=0;perimeter=rectanglePerimeter;"
               "noLabel=0;labelPadding=0;allowArrows=0;connectable=0;expand=0;recursiveResize=0;editable=1;"
               "pointerEvents=0;absoluteArcSize=1;container=1;collapsible=0;")
C4_REL = ("endArrow=blockThin;html=1;fontSize=10;fontColor=#404040;strokeWidth=1;endFill=1;strokeColor=#828282;"
          "elbow=vertical;metaEdit=1;endSize=14;startSize=14;jumpStyle=arc;jumpSize=16;rounded=0;")
C4_TYPE_NAME = {"c4.person": "Person", "c4.external_person": "Person", "c4.system": "Software System",
                "c4.external_system": "Software System", "c4.container": "Container", "c4.database": "Container",
                "c4.component": "Component"}
C4_COLOURS = {   # fill, stroke, text (draw.io's, as C4_STYLE)
    "c4.person": ("#083F75", "#06315C", "#ffffff"), "c4.external_person": ("#6C6477", "#4D4D4D", "#ffffff"),
    "c4.system": ("#1061B0", "#0D5091", "#ffffff"), "c4.external_system": ("#8C8496", "#736782", "#ffffff"),
    "c4.container": ("#23A2D9", "#0E7DAD", "#ffffff"), "c4.database": ("#23A2D9", "#0E7DAD", "#ffffff"),
    "c4.component": ("#63BEF2", "#2086C9", "#ffffff"),
}
C4_LEGEND = [("c4.person", "Person"), ("c4.system", "Software system"), ("c4.external_system", "External system"),
             ("c4.container", "Container"), ("c4.component", "Component")]

UML_STYLE = {   # Sidebar.js, the UML palette
    "uml.actor": "shape=umlActor;verticalLabelPosition=bottom;verticalAlign=top;html=1;outlineConnect=0;",
    "uml.usecase": "ellipse;whiteSpace=wrap;html=1;",
    "uml.state": "rounded=1;arcSize=40;whiteSpace=wrap;html=1;",
    "uml.initial": "ellipse;html=1;shape=startState;fillColor=#000000;strokeColor=#000000;",
    "uml.final": "ellipse;html=1;shape=endState;fillColor=#000000;strokeColor=#000000;",
    "uml.action": "rounded=1;arcSize=40;whiteSpace=wrap;html=1;",
    "uml.decision": "rhombus;html=1;",
    "uml.merge": "rhombus;html=1;",
    "uml.fork": "shape=line;html=1;strokeWidth=6;strokeColor=#000000;",
    "uml.join": "shape=line;html=1;strokeWidth=6;strokeColor=#000000;",
    "uml.component": "shape=module;jettyWidth=8;jettyHeight=4;whiteSpace=wrap;html=1;align=center;",
    "uml.node": ("shape=cube;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;darkOpacity=0.05;"
                 "darkOpacity2=0.1;size=12;"),
    "uml.artifact": "shape=note;whiteSpace=wrap;html=1;size=12;",
    "uml.class": "verticalAlign=top;align=left;overflow=fill;html=1;whiteSpace=wrap;",
    "uml.interface": "verticalAlign=top;align=left;overflow=fill;html=1;whiteSpace=wrap;",
    "uml.abstract": "verticalAlign=top;align=left;overflow=fill;html=1;whiteSpace=wrap;",
    "uml.enum": "verticalAlign=top;align=left;overflow=fill;html=1;whiteSpace=wrap;",
}
# relation -> (draw.io end arrow, end fill, start arrow, start fill, dashed)
REL_STYLE = {
    "inherit": ("block", "0", "none", "0", False), "implement": ("block", "0", "none", "0", True),
    "assoc": ("open", "0", "none", "0", False), "line": ("none", "0", "none", "0", False),
    "compose": ("diamondThin", "1", "none", "0", False), "aggregate": ("diamondThin", "0", "none", "0", False),
    "depend": ("open", "0", "none", "0", True), "include": ("open", "0", "none", "0", True),
    "extend": ("open", "0", "none", "0", True), "flow": ("open", "0", "none", "0", False),
}
# how the drawing marks the ends of each relation: (at the start, at the end)
REL_HEADS = {"inherit": (None, "triangle"), "implement": (None, "triangle"), "assoc": (None, "open"),
             "line": (None, None), "compose": (None, "diamond_filled"), "aggregate": (None, "diamond"),
             "depend": (None, "open"), "include": (None, "open"), "extend": (None, "open"), "flow": (None, "open")}


def stencil_style(t, cloud=None):
    """draw.io's style for an infrastructure type: AWS's or Azure's when the person named that cloud, else draw.io's
    network shapes; a labelled box when none fits."""
    if cloud == "aws" and t in AWS_STENCIL:
        return AWS + AWS_STENCIL[t] + ";"
    if cloud == "azure" and t in AZURE_STENCIL:
        return AZURE + AZURE_STENCIL[t] + ";"
    if t in NETWORK_STENCIL:
        return NET + NETWORK_STENCIL[t] + ";"
    if t == "database":
        return ("shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=8;fillColor=#CCCCCC;"
                "strokeColor=#6881B3;strokeWidth=2;verticalLabelPosition=bottom;verticalAlign=top;")
    return FALLBACK


def stencil_type(style):
    """The type a draw.io style draws, read back (a file from draw.io, or one changed there)."""
    m = re.search(r"falkenType=([\w.]+)", style or "")
    if m and (m.group(1) in TYPES):
        return m.group(1)
    m = re.search(r"shape=mxgraph\.networks\.(\w+)", style or "")
    if m:
        rev = {v: k for k, v in NETWORK_STENCIL.items() if k not in ("dns", "cache")}
        rev.update({"users": "user", "user_female": "user", "pc": "laptop", "desktop_pc": "laptop",
                    "virtual_pc": "vm", "proxy_server": "server", "nas_filer": "storage", "server_storage": "storage",
                    "external_storage": "storage", "tablet": "phone", "phone_1": "phone", "phone_2": "phone",
                    "hub": "switch", "modem": "router", "wireless_hub": "switch", "mainframe": "server"})
        return rev.get(m.group(1))
    m = re.search(r"resIcon=mxgraph\.aws4\.(\w+)", style or "")
    if m:
        rev = {v: k for k, v in AWS_STENCIL.items() if k not in ("vm", "web")}
        return rev.get(m.group(1), "server")
    m = re.search(r"img/lib/azure2/([\w/]+\.svg)", style or "")
    if m:
        rev = {v: k for k, v in AZURE_STENCIL.items() if k not in ("vm",)}
        return rev.get(m.group(1), "server")
    if "shape=umlActor" in (style or ""):
        return "uml.actor"
    if "shape=endState" in (style or ""):
        return "uml.final"
    if "shape=startState" in (style or ""):
        return "uml.initial"
    if "shape=module" in (style or "") or "shape=component" in (style or ""):
        return "uml.component"
    if "shape=cube" in (style or ""):
        return "uml.node"
    return None


ARROW_REL = [   # UML relation spellings, longest first: (spelling, relation, the head is at the left)
    ("<|--", "inherit", True), ("--|>", "inherit", False), ("<|..", "implement", True), ("..|>", "implement", False),
    ("*--", "compose", True), ("--*", "compose", False), ("o--", "aggregate", True), ("--o", "aggregate", False),
    ("<..", "depend", True), ("..>", "depend", False), ("..", "depend", False),
]
REL_ARROW = {"inherit": "--|>", "implement": "..|>", "compose": "--*", "aggregate": "--o", "depend": "..>",
             "assoc": "-->", "line": "--", "include": "..>", "extend": "..>", "flow": "->"}


# --- Groups in draw.io ----------------------------------------------------------------------------

AWS_GROUP = ("outlineConnect=0;gradientColor=none;html=1;whiteSpace=wrap;fontSize=12;fontStyle=0;container=1;"
             "pointerEvents=0;collapsible=0;recursiveResize=0;shape=mxgraph.aws4.group;grIcon=mxgraph.aws4.")
AWS_GROUPS = [   # (words in the group's name, icon, its line and words colour, dashed) as Sidebar-AWS4.js has them
    (("vpc",), "group_vpc2", "#8C4FFF", "#AAB7B8", "0"),
    (("region",), "group_region", "#00A4A6", "#147EBA", "1"),
    (("subnet", "security group"), "group_security_group", "#00A4A6", "#147EBA", "0"),
    (("aws", "amazon", "cloud"), "group_aws_cloud_alt", "#232F3E", "#232F3E", "0"),
    (("data center", "datacenter", "centro de datos", "cpd", "corporate"), "group_corporate_data_center",
     "#7D8998", "#5A6C86", "0"),
    (("on premise", "on-premise", "office", "oficina"), "group_on_premise", "#7D8998", "#5A6C86", "0"),
]
ZONE_STYLE = ("rounded=1;absoluteArcSize=1;arcSize=16;whiteSpace=wrap;html=1;container=1;collapsible=0;dashed=1;"
              "verticalAlign=top;align=left;spacingLeft=10;spacingTop=2;fontStyle=1;fontSize=12;fontColor=#1f4e79;")
GROUP_STYLE = {
    "boundary": C4_BOUNDARY,
    "lane": "swimlane;swimlaneCorners=1;whiteSpace=wrap;html=1;startSize=30;container=1;collapsible=0;fontStyle=1;",
    "node": ("shape=cube;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;darkOpacity=0.05;darkOpacity2=0.1;"
             "size=10;verticalAlign=top;align=left;spacingLeft=10;spacingTop=4;fontStyle=1;container=1;collapsible=0;"),
    "package": ("shape=folder;fontStyle=1;spacingTop=10;tabWidth=40;tabHeight=14;tabPosition=left;html=1;"
                "whiteSpace=wrap;verticalAlign=top;align=left;spacingLeft=10;container=1;collapsible=0;"),
    "system": ("whiteSpace=wrap;html=1;verticalAlign=top;fontStyle=1;container=1;collapsible=0;fillColor=#ffffff;"
               "strokeColor=#555555;"),
}


def group_style(kind, name, cloud=None, fill=None, stroke=None):
    """draw.io's style for a group: AWS's group shapes when the person named AWS, else a style per kind."""
    if cloud == "aws" and kind in ("zone", None):
        low = fold(name)
        for words, icon, line, ink, dashed in AWS_GROUPS:
            if any(w in low for w in words):
                return (AWS_GROUP + icon + f";strokeColor={line};fillColor=none;verticalAlign=top;align=left;"
                        f"spacingLeft=30;fontColor={ink};dashed={dashed};")
    if kind in GROUP_STYLE:
        return GROUP_STYLE[kind]
    return ZONE_STYLE + (f"fillColor={fill};strokeColor={stroke};" if fill else "")


def cloud_of(text):
    """'aws' or 'azure' when a description names that cloud, else None."""
    low = fold(text)
    if re.search(r"\b(aws|amazon web services|amazon)\b", low):
        return "aws"
    if re.search(r"\b(azure|microsoft cloud)\b", low):
        return "azure"
    return None
