"""Explicit question plans; paragraph numbers refer to frozen DOCX extraction v2."""

SEED = 1900100
SOURCES = {
    "tr": "38799-j00.docx",
    "bs": "38104-j00.docx",
    "intro": "38523-1-j00_s00-s06.docx",
    "mac": "38523-1-j00_s0701-s070112.docx",
    "ul": "38523-1-j00_s070113-s07011325.docx",
    "drx": "38523-1-j00_s070115-s07014.docx",
    "rrc": "38523-1-j00_s08-s0814.docx",
    "si": "38523-1-j00_s0815-s08161.docx",
    "meas": "38523-1-j00_s08162-s0827.docx",
    "nas": "38523-1-j00_s09-s103.docx",
    "ma": "38523-1-j00_s104-s11.docx",
    "sl": "38523-1-j00_s12-s14.docx",
}


def plans() -> list[dict]:
    result = []

    def add(source, kind, question, paragraphs, *, answer=None, context=(), table=None):
        refs = [(source, p) if isinstance(p, int) else p for p in paragraphs]
        result.append(
            {
                "source": source,
                "question_type": kind,
                "question": question,
                "facts": [{"paragraphs": refs, "text": answer}]
                if answer
                else [{"paragraphs": [p], "text": None} for p in refs],
                "context": [(source, p) if isinstance(p, int) else p for p in context],
                "table": table,
            }
        )

    for p, question in [
        (128, "Which two components make up a WAB-node?"),
        (130, "Does the WAB study consider a CU-DU split of the WAB-gNB?"),
        (131, "What minimum relationship to UE functionality is assumed for the WAB-MT?"),
        (138, "Can a WAB-gNB serve WAB-MTs?"),
        (
            142,
            "Can legacy UEs connect to a WAB-gNB, and do those UEs require WAB-specific enhancements?",
        ),
        (
            146,
            "Which nodes can be neighbour NG-RAN nodes in the WAB architecture, and can OAM traffic use the backhaul PDU sessions?",
        ),
        (157, "Why are the illustrated L2TP-based WAB solutions outside the study scope?"),
        (193, "What does RAN3 assume about the WAB-gNB's PLMN while a WAB-node moves?"),
        (
            249,
            "What scalability role and control-plane interface does an NR Femto Gateway concentrate in NG architecture Option 2?",
        ),
        (
            254,
            "How does an NR Femto Gateway appear to an AMF and to an NR Femto node, and does its presence change the NG interface?",
        ),
    ]:
        add("tr", "single-passage", question, [p])
    for p, question in [
        (
            161,
            "What is the sequence of WAB-MT setup in Phase 1 of WAB-node integration, including authorization and backhaul session establishment?",
        ),
        (
            170,
            "What can happen to served UEs and NG/Xn connections when a WAB-gNB loses service authorization?",
        ),
        (
            178,
            "If OAM provisions a moving WAB-node based on its location, what connectivity condition must be ensured?",
        ),
        (
            198,
            "When a WAB-MT's PSA UPF remains unchanged during mobility, what happens to its PDU-session IP addresses and the backhauled NG/Xn connections?",
        ),
    ]:
        add("tr", "procedure-condition", question, [p])
    for ps, question in [
        (
            [132, 133, 136],
            "Which radio interface serves UEs from a WAB-gNB, is NTN used on that access link, and which in-band access/backhaul NTN scenario is excluded?",
        ),
        (
            [168, 169],
            "What different rights do WAB-MT authorization and WAB-gNB service authorization grant, and who can perform the latter?",
        ),
        (
            [139, 140, 141],
            "Must a WAB-gNB and WAB-MT use the same PLMN, and which public/private network types may each connect to?",
        ),
        (
            [218, 219],
            "In the two-logical-WAB-gNB mobility solution, how are connected UEs handled versus idle/inactive UEs, and when are old cells removed?",
        ),
        (
            [242, 269],
            "How do NR Femto NG architecture Options 1 and 4 differ in the node's role, its connection to 5GC, and concentration of control/user planes?",
        ),
    ]:
        add("tr", "multi-evidence", question, ps)
    for ps, question, context in [
        (
            [176],
            "Which broadcast configuration parameters are examples of values that may need updating as a WAB-node moves?",
            [173],
        ),
        (
            [185],
            "Who configures and can reconfigure a WAB-gNB cell's TAC/RANAC, must these match the co-located WAB-MT serving cell, and why can the broadcast values change?",
            [],
        ),
        (
            [259],
            "For NR Femto NG architecture Option 3, how many SCTP associations and common-procedure stream-identifier pairs are used per NG-C interface instance, and what does the concentrator hide from the AMF?",
            [],
        ),
        (
            [267],
            "What maximum number of streams per SCTP association is cited for NR Femto Option 3, and how does the concentrator map AMF-side streams to Femto-side associations?",
            [],
        ),
        (
            [305, 306],
            "For NR Femto Xn architecture Option B, what Xn-Gateway connection limits apply to a Femto node versus a gNB, and how does the Femto node know its gateway?",
            [],
        ),
        (
            [307],
            "In NR Femto Xn architecture Option B, are inter-gateway interfaces or more than two SCTP hops for routing XnAP allowed?",
            [],
        ),
    ]:
        add("tr", "table-parameter", question, ps, context=context)

    for src, p, question in [
        (
            "intro",
            116,
            "Does the absence of an explicit conformance test mean a signalling feature is unimportant, and how is it tested instead?",
        ),
        (
            "intro",
            123,
            "Where does each protocol test case record the core-specification conformance requirements that determine its scope?",
        ),
        (
            "intro",
            134,
            "What information do PLMN1, PLMN2 and similar identifiers associate with a test cell?",
        ),
        (
            "intro",
            3399,
            "Which mobility procedures are common to RRC_IDLE and RRC_INACTIVE, which update is specific to RRC_INACTIVE, and what happens on selection of a new PLMN?",
        ),
        (
            "ul",
            61,
            "How can an uplink grant be supplied, what is needed before MAC transmits on UL-SCH, and where does MAC obtain HARQ information?",
        ),
        (
            "ul",
            1773,
            "What information does Buffer Status Reporting provide, and to which network entity?",
        ),
        (
            "rrc",
            1292,
            "In multi-beam operation, what does a UE assume about paging and Short Messages across beams, who chooses reception beams, and does RAN- versus CN-initiated paging change the paging message?",
        ),
        (
            "rrc",
            2105,
            "What characterizes a critical protocol extension and what agreement must prevent an encoder from sending an unsupported PDU version?",
        ),
        (
            "si",
            3508,
            "How can Short Messages be transmitted on PDCCH, including RNTI, DCI format and association with a Paging message?",
        ),
        (
            "nas",
            1767,
            "What is the purpose of the NAS security mode control procedure, including the communicating entities and security material used?",
        ),
        (
            "ma",
            916,
            "What can the network-requested PDU session release procedure release for an MA PDU session?",
        ),
        (
            "sl",
            4134,
            "Which SCI field determines the sub-channel assignment for sidelink transmission?",
        ),
        (
            "sl",
            4702,
            "How are PDCP SN and COUNT associated with a ROHC-compressed packet, and which SDAP content is not header-compressed?",
        ),
        (
            "meas",
            6402,
            "Which measurement lists does an RRC_CONNECTED UE maintain, which object/reporting types are included, and must every object and reporting configuration be linked?",
        ),
        (
            "rrc",
            694,
            "What is a PEI occasion, how often does a UE monitor one, and how is PEI reception handled across multiple beams?",
        ),
    ]:
        add(src, "single-passage", question, [p])
    for src, p, question in [
        (
            "intro",
            125,
            "How must a test present release-specific conformance requirements when release differences affect its preconditions, sequence or message contents?",
        ),
        (
            "intro",
            149,
            "How must a test document message/IE content that differs from the defaults, and what is assumed when specific content is absent?",
        ),
        (
            "intro",
            14136,
            "Whose parameters does a UE use when evaluating Srxlev/Squal of non-serving cells, versus the final cell-selection-criterion check?",
        ),
        (
            "drx",
            835,
            "Must MAC monitor an incomplete PDCCH occasion when Active Time starts or ends in its middle?",
        ),
        (
            "rrc",
            2336,
            "When may a MUSIM device request a temporary UE capability restriction with Network A, what RATs can A and B use, and what network permission is required?",
        ),
        (
            "si",
            6203,
            "What happens if a lower-layer LBT procedure finds the channel occupied, and which indication is sent to MAC if transmission is not performed?",
        ),
        (
            "meas",
            87,
            "What does the measurement reporting procedure transfer, and which security prerequisite must hold before the UE initiates it?",
        ),
        (
            "ma",
            15,
            "For a UE registered on 3GPP and non-3GPP access in the same PLMN, when may UL NAS TRANSPORT include an S-NSSAI while requesting a new MA PDU session?",
        ),
    ]:
        add(src, "procedure-condition", question, [p])
    add(
        "intro",
        "multi-evidence",
        "When can an optional UE function be conformance-tested, and what declaration determines whether it is implemented?",
        [111, 112],
    )
    add(
        "mac",
        "multi-evidence",
        "In the contention-free RACH test, what preamble is sent after RRCReconfiguration supplies RACH-ConfigDedicated, and what happens if no matching response arrives while the transmission counter remains below PREAMBLE_TRANS_MAX?",
        [127, 129, 130, 133, 135, 136],
    )
    add(
        "si",
        "multi-evidence",
        "How do the discard rules for incomplete SIB7 warning messages and incomplete SIB12 differ, including timeout and cell (re-)selection?",
        [4345, ("sl", 5769)],
    )
    add(
        "meas",
        "multi-evidence",
        "Compare when a UE may discard VarConnEstFailReport versus VarRA-Report: give each retention interval and the event from which it is measured.",
        [1484, 4932],
    )
    add(
        "si",
        "multi-evidence",
        "Compare the triggers for configured UE assistance about leaving RRC_CONNECTED and configured MUSIM assistance about gap preference.",
        [8834, 9123],
    )
    for src, ps, question, context in [
        (
            "intro",
            [13566],
            "For an MS supporting none of EC-GSM-IoT, Category M1 or NB1, what range, step size, disabled-search option and absent-SIM default apply to periodic higher-priority PLMN search timer T?",
            [],
        ),
        (
            "ul",
            [1487],
            "How many SR configurations may MAC have, what resources constitute a configuration, and what is the per-logical-channel, per-BWP PUCCH-resource limit?",
            [],
        ),
        ("sl", [351], "What UTC epoch and units define Tref for sidelink synchronization?", []),
        (
            "intro",
            [1819],
            "With MinimumPeriodicSearchTimer configured, after switch-on camping on an NG-RAN VPLMN with higher-priority NG-RAN PLMNs available, what is the earliest first attempt to access HPLMN, EHPLMN or a higher-priority PLMN?",
            [1816, 1818],
        ),
    ]:
        add(src, "table-parameter", question, ps, context=context)

    def table(source, caption, row, column, value, context, question, answer, notes=()):
        add(
            source,
            "table-parameter",
            question,
            value,
            answer=answer,
            context=[caption, *row, *column, *context, *notes],
            table={
                "caption": caption,
                "row_key": row,
                "column_header": column,
                "cell_value": value,
                "footnotes": list(notes),
            },
        )

    table(
        "mac",
        5,
        [13, 15, 18, 19],
        [7, 8],
        [14, 16, 20],
        [4, 11, 12],
        "Unless a Layer 2 test specifies its own values, what periodicBSR-Timer, retxBSR-Timer and phr-Config settings does MAC-CellGroupConfig use?",
        "periodicBSR-Timer = infinity; retxBSR-Timer = sf10240; phr-Config selects release (NULL). Test-case-specific values override these defaults.",
    )
    table(
        "mac",
        32,
        [44],
        [33, 34, 35],
        [45, 46, 47, 48],
        [],
        "Under pc_NGEN_DC in the default MAC test environment, identify the PCell, PSCell and E-UTRA/NR system information combinations.",
        "NG-RAN E-UTRA Cell 1 is PCell; NR Cell 1 is PSCell. EUTRA uses System information Combination 1; NR is N/A.",
    )
    table(
        "mac",
        54,
        [89, 95],
        [55, 56, 57, 58],
        [96, 97, 98, 94],
        [],
        "For pc_NE_DC with Multi-PDN/Multi-PDU Sessions TRUE in default MAC preamble parameters, what connectivity, bearers, test loop and primary test DRB are specified?",
        "Connectivity(NE-DC); at least two MN Terminated MCG bearers and one SN terminated SCG bearer; Test loop function(On). The primary test DRB is the SN Terminated SCG bearer unless the test explicitly specifies otherwise.",
    )

    for p, question in [
        (
            670,
            "What is Aggregated BS Channel Bandwidth, what carrier arrangement does it describe, and in which units is it measured?",
        ),
        (677, "What part of an antenna-array radiation pattern is called the beam?"),
        (680, "Which directions form a beam direction pair?"),
        (686, "What is a BS transmission bandwidth configuration?"),
        (740, "Which frequency edges determine Radio Bandwidth?"),
        (
            741,
            "What does Railway Mobile Radio encompass, and to which NR bands is it limited in this specification?",
        ),
        (748, "What is a receiver target and which BS types does the definition name?"),
        (770, "What is transmission bandwidth and in which units is it measured?"),
        (
            945,
            "How do measurement uncertainty and test tolerances relate minimum requirements to conformance test requirements, including possible zero tolerances?",
        ),
        (
            968,
            "Which BS classes do the requirements cover by default, and do their deployment scenarios differ for BS with and without connectors?",
        ),
        (
            1207,
            "Do requirements apply to both contiguous and non-contiguous BS spectrum configurations by default?",
        ),
        (
            1248,
            "Unless otherwise stated, which frequency sub-ranges are included when TS 38.104 refers to FR2?",
        ),
        (1263, "Which NR operating bands can be applied for ATG operation?"),
        (
            1613,
            "How may UE channel bandwidths and bandwidth parts be placed inside a BS channel bandwidth, and what containment and size constraints apply?",
        ),
        (
            4033,
            "What does the synchronization raster indicate, and when does a UE use it for system acquisition?",
        ),
    ]:
        add("bs", "single-passage", question, [p])
    for p, question in [
        (
            950,
            "Where are BS type 1-C requirements applied in normal operation, and how does external amplification or filtering change the reference connector?",
        ),
        (
            1213,
            "When a multi-band-capable BS connector is configured for single-band operation, which requirements/provisions apply and how are other antenna connectors treated during testing?",
        ),
        (
            4550,
            "For n41/n90 operation in Japan, what rated-power cap applies to BS type 1-H and BS type 1-C, including aggregation across connectors?",
        ),
        (
            4805,
            "Over what resources, subframes and time periods is NR-carrier EVM measured, and must measurement windows align with radio frames?",
        ),
        (
            4872,
            "How do occupied-bandwidth limits differ between an individual NR carrier and intra-band contiguous carrier aggregation for BS type 1-C/1-H?",
        ),
        (
            5097,
            "For BS type 1-C in n41/n90 in Japan, how are absolute ACLR limits applied across antenna connectors?",
        ),
        (
            5988,
            "For own/different BS receiver protection from transmitter spurious emissions, what duplex operation is covered and where is measurement made for BS type 1-C versus 1-H?",
        ),
        (
            6898,
            "For transmitter spurious-emission co-location protection, what coupling loss and relative BS-class assumption are used?",
        ),
    ]:
        add("bs", "procedure-condition", question, [p], context=[6897] if p == 6898 else [])
    for ps, question in [
        (
            [689, 690],
            "How do BS type 1-O and BS type 2-O differ in frequency range, and what requirements/interface do they share?",
        ),
        ([771, 772, 773], "Distinguish transmitter OFF, ON and transient periods."),
        (
            [754, 755],
            "How do the single-band connector and single-band RIB definitions differ, and can either support multiple operating bands without qualifying as multi-band?",
        ),
        (
            [4540, 4541],
            "For BS type 1-C, compare the permitted carrier output-power deviation from the manufacturer's rated value in normal and extreme conditions.",
        ),
        (
            [1233, 1234],
            "For BS type 1-O co-location, what BS-class assumption is made and which co-location requirements are optional versus mandatory?",
        ),
    ]:
        add("bs", "multi-evidence", question, ps)
    table(
        "bs",
        1249,
        [1252, 1254, 1255, 1257],
        [1250, 1251],
        [1253, 1256, 1258],
        [],
        "What frequency intervals define FR1, FR2-1 and FR2-2 in Table 5.1-1?",
        "FR1: 410-7125 MHz; FR2-1: 24250-52600 MHz; FR2-2: 52600-71000 MHz.",
    )
    table(
        "bs",
        1265,
        [1275],
        [1267, 1269, 1270, 1272, 1273],
        [1276, 1277, 1278],
        [],
        "For NR band n1, what are the BS-receive uplink and BS-transmit downlink ranges and duplex mode?",
        "UL 1920-1980 MHz; DL 2110-2170 MHz; FDD.",
    )
    add(
        "bs",
        "table-parameter",
        "What strict transmitter OFF power spectral-density limit applies to BS type 1-C versus BS type 1-H, and at which connector?",
        [4711, 4713],
    )
    table(
        "bs",
        1619,
        [1678],
        [1620, 1644],
        [1694],
        [],
        "In FR1, how many resource blocks does the transmission bandwidth configuration specify at 30 kHz SCS and 100 MHz channel bandwidth?",
        "273 resource blocks.",
    )
    table(
        "bs",
        1766,
        [1814],
        [1767, 1795, 1796],
        [1830],
        [],
        "What is the minimum FR1 guardband for 30 kHz SCS and 100 MHz channel bandwidth?",
        "845 kHz.",
    )
    table(
        "bs",
        4512,
        [4515, 4517, 4519],
        [4513, 4514],
        [4516, 4518, 4520],
        [],
        "What rated carrier output-power limits apply to Wide Area, Medium Range and Local Area BS type 1-C?",
        "Wide Area: no upper limit; Medium Range: at most 38 dBm; Local Area: at most 24 dBm.",
        [4521],
    )
    table(
        "bs",
        4571,
        [4577],
        [4572, 4573, 4574, 4575, 4576],
        [4578, 4579],
        [],
        "For QPSK on PDCCH, what down/up RE power-control dynamic range applies, and what carrier-output-power restriction still holds?",
        "Down -6 dB, up +4 dB. Output power per carrier must not exceed the base station's maximum output power.",
        [4595],
    )
    table(
        "bs",
        4752,
        [4755, 4757],
        [4753, 4754],
        [4756, 4758],
        [4751],
        "For BS type 1-C/1-H, what transmitter transient-period lengths are specified for OFF-to-ON and ON-to-OFF?",
        "The transient period must be shorter than 10 microseconds for each transition.",
    )
    table(
        "bs",
        4770,
        [4773, 4775, 4777],
        [4771, 4772],
        [4774, 4776, 4778],
        [],
        "What frequency-error accuracies apply to Wide Area, Medium Range and Local Area BS type 1-C/1-H?",
        "Wide Area: +/-0.05 ppm; Medium Range and Local Area: +/-0.1 ppm.",
    )
    table(
        "bs",
        4786,
        [4797],
        [4787, 4788],
        [4798, 4799],
        [],
        "For 1024QAM PDSCH on BS type 1-C/1-H, what EVM is required at or below 4.2 GHz versus above 4.2 GHz?",
        "2.5% at or below 4.2 GHz; 2.8% above 4.2 GHz.",
        [4800, 4801],
    )
    add(
        "bs",
        "table-parameter",
        "What BS-to-UE minimum ground distance characterizes the Macro Cell scenarios used to derive Wide Area BS requirements?",
        [970],
    )
    add(
        "bs",
        "table-parameter",
        "For BS type 1-C/1-H, compare maximum time alignment error for intra-band contiguous and non-contiguous carrier aggregation, with or without MIMO, and state the ATG exception.",
        [4816, 4817, 4813],
    )
    return result
