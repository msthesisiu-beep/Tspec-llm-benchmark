"""Source-inspected additional drafts, not a paragraph-to-question quota filler.

Paragraph identities use the unchanged DOCX v2 extraction order. Each answer is
deliberately bounded to what its cited paragraphs establish; cited specifications
are not silently imported as additional evidence.
"""

def plans():
    result = []

    def add(source, kind, question, facts, context=(), table=None):
        result.append({
            "source": source,
            "question_type": kind,
            "question": question,
            "facts": [{"text": text, "paragraphs": [(source, p) for p in paragraphs]}
                      for text, paragraphs in facts],
            "context": [(source, p) for p in context],
            "table": table,
        })

    add("tr", "single-passage",
        "How does a WAB-MT obtain IP addresses for its PDU sessions?",
        [("It obtains IP addresses in the same manner as a legacy UE.", [180])])
    add("tr", "procedure-condition",
        "When a WAB-gNB protects OAM, NG or Xn traffic using IPsec tunnel mode, is allocation of the inner tunnel IP addresses within 3GPP scope?",
        [("Allocation of the inner tunnel IP addresses is outside 3GPP scope.", [182])])
    add("tr", "single-passage",
        "Which mobility procedures does a moving WAB-MT reuse within the backhaul RAN?",
        [("It reuses the legacy UE mobility handover procedures.", [196])])
    add("tr", "procedure-condition",
        "If mobility requires a WAB-MT's PSA UPF to change, what happens to backhaul PDU sessions and the outer IP addresses used for WAB-gNB NG/Xn transport?",
        [("New backhaul PDU sessions need to be established using existing mechanisms; the outer IP addresses used for the WAB-gNB's NG and Xn transport change.", [200])])
    add("tr", "single-passage",
        "During WAB-node movement, must the WAB-MT remain connected to its home PLMN?",
        [("No. The WAB-MT may connect to a PLMN different from its HPLMN.", [202])])
    add("tr", "procedure-condition",
        "In the proposed single-logical-WAB-gNB Option 1 for changing a UE's AMF, how is migration triggered and when can the original NG connection be removed?",
        [("The WAB-gNB establishes an NG connection to the new AMF while maintaining connections to both AMFs, and reports the new TAC only to the new AMF.", [224]),
         ("It updates system information with the new TAC; detection of that TAC causes the UE to initiate Mobility Registration Update. The old NG connection can be removed after all UEs have migrated.", [224]),
         ("This is a study option whose feasibility and CN impact need confirmation; gNB behaviour modifications may be needed.", [222, 225])],
        context=[223])
    add("tr", "procedure-condition",
        "In the proposed single-logical-WAB-gNB Option 3, how is the TAC handled during AMF change and what core-network enhancement is needed?",
        [("The WAB-gNB retains its TAC, indicates it to the new AMF when establishing NG, and removes it from the initial AMF's supported-TAC list.", [230]),
         ("UE context transfer between old and new AMFs is then triggered and requires core-network enhancements.", [230]),
         ("This remains a study option with feasibility and CN impact needing confirmation.", [222])],
        context=[229])
    add("tr", "single-passage",
        "When WAB access and backhaul links mutually interfere, what coordination starting point and co-location discovery are contemplated?",
        [("Resource coordination may be needed; the IAB resource-coordination mechanism can be considered as a starting point. The backhaul gNB may need to discover that the WAB-MT and WAB-gNB are co-located.", [232])])
    add("tr", "multi-evidence",
        "What radio-technology, UE-impact and scaling assumptions frame the NR Femto study?",
        [("An NR Femto node supports only NR.", [236]),
         ("No impact on the UE is in scope.", [237]),
         ("A large number of NR Femto nodes should be supported scalably.", [238])],
        context=[235])
    add("tr", "multi-evidence",
        "Why does the NG architecture evaluation identify direct NR Femto-to-5GC Option 1 as unsuitable for some deployments?",
        [("It can be unsuitable with large numbers of NR Femtos and/or a non-virtualized 5GC.", [319]),
         ("It is unsuitable for residential deployments with frequent NR Femto switch-on/off.", [320])],
        context=[312, 318])
    add("tr", "single-passage",
        "What operational benefit does the NR Femto Gateway NG option offer operators already using a 4G HeNB Gateway?",
        [("It lets such operators capitalize on their existing operating model and integration process for 5G Femtos.", [325])],
        context=[321, 322])
    add("tr", "multi-evidence",
        "Which SCTP consistency requirements are disadvantages of the NR Femto NG SCTP-concentrator option?",
        [("It requires consistent configuration and handling of SCTP stream identifiers.", [338]),
         ("It requires consistent SCTP implementation across AMFs, concentrators and NR Femtos.", [339])],
        context=[332, 337])
    add("tr", "multi-evidence",
        "Which F1-C operational and transport concerns are identified for NR Femto as a gNB-DU?",
        [("F1-C was not designed for frequent switch-on/off and is normally operator-managed and statically configured.", [346]),
         ("Internet backhaul can create latency and reliability problems that do not meet stringent F1-C requirements.", [348])],
        context=[342, 345])
    add("tr", "table-parameter",
        "Which three disadvantages does the NR Femto Xn architecture comparison list for Option B?",
        [("Some stage-3 specification impacts; some control-plane-message processing delay; and difficulty selecting an optimal Xn Gateway deployment location.", [366, 367, 368])],
        context=[355, 358, 362],
        table={"caption": [355], "row_key": [362], "column_header": [358],
               "cell_value": [366, 367, 368], "footnotes": []})
    add("tr", "multi-evidence",
        "How do NR Femto open, hybrid and closed access modes differ in cell configuration and CAG access control?",
        [("Open mode activates a PLMN cell accessible to legacy UEs without CAG access control.", [371]),
         ("Hybrid mode broadcasts both plmn-IdentityInfoList and npn-IdentityInfoList-r16 in SIB1 without cellReservedForOtherUse. CAG-capable UEs need an allowed CAG-ID broadcast by the cell; legacy UEs without CAG support see a normal PLMN cell.", [372]),
         ("Closed mode activates an NPN-only cell with cellReservedForOtherUse set to true; access is limited to UEs whose allowed CAG list includes a broadcast CAG-ID.", [373])],
        context=[370])
    add("tr", "single-passage",
        "Must the local UPF be integrated into an NR Femto node to support local services?",
        [("No. The local UPF may be stand-alone or co-located with the NR Femto node.", [376])])
    add("tr", "multi-evidence",
        "Which local-service aspects are identified as outside RAN3 scope and potentially needing further analysis for NR Femto?",
        [("Scalability of local UPF discovery, for example with mobile edge computing.", [378]),
         ("N4 interface switch-on/off and N4 interface aggregation.", [379, 380])],
        context=[377])

    add("bs", "multi-evidence",
        "For BS type 1-H, where are radiated and conducted characteristics defined?",
        [("Radiated characteristics are defined over the air at the operating-band-specific Radiated Interface Boundary (RIB).", [956]),
         ("Conducted characteristics are defined at individual or groups of TAB connectors at the transceiver array boundary between the transceiver-unit array and composite antenna.", [957])],
        context=[954])
    add("bs", "single-passage",
        "What makes up the composite antenna, and what does its radio distribution network do?",
        [("It contains an antenna array and a linear passive radio distribution network (RDN). The RDN distributes RF power from the transceiver-unit array to the antenna array and/or collected radio signals in the reverse direction, in an implementation-specific way.", [960])])
    add("bs", "table-parameter",
        "What minimum transmitter-unit and receiver-unit counts apply to a BS type 1-O transceiver-unit array, and may these be combined?",
        [("At least eight transmitter units and at least eight receiver units are required. They may be combined into transceiver units and can transmit/receive parallel independent modulated symbol streams.", [966])])
    add("bs", "single-passage",
        "Who determines the exact circumstances in which region-specific BS requirements apply, and can these requirements be optional or mandatory?",
        [("Local or regional regulation determines the exact circumstances, which are normally not specified by 3GPP. Requirements may be optional or made mandatory by that regulation.", [986])])
    add("bs", "table-parameter",
        "For NR bands restricted to shared-spectrum channel access, what is the maximum deviation from nominal channel spacing for adjacent non-aggregated carriers versus intra-band contiguous carrier aggregation?",
        [("For adjacent NR carriers under clause 5.4.1.1, the maximum deviation is 40 kHz.", [3349]),
         ("For intra-band contiguous carrier aggregation, it is 300 kHz.", [3367])])
    add("bs", "procedure-condition",
        "What spacing quantization applies to adjacent intra-band contiguously aggregated NR carriers, and how may spacing be reduced below nominal?",
        [("Spacing must be a multiple of the least common multiple of channel raster and subcarrier spacing.", [3351]),
         ("It may be adjusted to any such multiple below nominal spacing to optimize a deployment.", [3366])])
    add("bs", "single-passage",
        "For intra-band non-contiguous carrier aggregation, how must spacing between NR component carriers in different sub-blocks compare with nominal spacing?",
        [("It must be larger than nominal channel spacing.", [3368])])
    add("bs", "single-passage",
        "What does the global frequency raster define, how are its reference frequencies used, and what overall frequency range does it cover?",
        [("It defines RF reference frequencies used in signalling to identify RF-channel, SS-block and other element positions. It covers 0 to 100 GHz.", [3371])])
    add("bs", "single-passage",
        "How does an operating band's channel raster relate to the global frequency raster and to carrier resource elements?",
        [("It is the subset of global RF reference frequencies applicable to the band's uplink/downlink channel positions. An RF-channel reference frequency maps to a carrier resource element, and channel-raster granularity may equal or exceed global-raster granularity.", [3395])])
    add("bs", "procedure-condition",
        "For bands n34, n38, n39, n48 and n40, to which transmissions is the shifted RF reference frequency applicable?",
        [("It is applicable only to uplink transmissions using 15 kHz subcarrier spacing.", [3399])])
    add("bs", "single-passage",
        "What determines channel-raster reference-frequency-to-resource-element mapping, and must it hold for every supported numerology?",
        [("The mapping depends on the total number of allocated resource blocks, applies to both uplink and downlink, and must hold for at least one numerology supported by the BS.", [3404])])
    add("bs", "table-parameter",
        "What global-raster spacing, reference-frequency offset, NR-ARFCN offset and NR-ARFCN range are specified for the 3000–24250 MHz frequency range?",
        [("The global spacing is 15 kHz; FREF-Offs is 3000 MHz; NREF-Offs is 600000; NREF ranges from 600000 to 2016666.", [3386, 3387, 3388, 3389])],
        context=[3374, 3375, 3376, 3377, 3378, 3379, 3385],
        table={"caption": [3374], "row_key": [3385],
               "column_header": [3375, 3376, 3377, 3378, 3379],
               "cell_value": [3386, 3387, 3388, 3389], "footnotes": []})
    add("bs", "table-parameter",
        "What global-raster spacing, reference-frequency offset, NR-ARFCN offset and NR-ARFCN range are specified for the 24250–100000 MHz frequency range?",
        [("The global spacing is 60 kHz; FREF-Offs is 24250.08 MHz; NREF-Offs is 2016667; NREF ranges from 2016667 to 3279165.", [3391, 3392, 3393, 3394])],
        context=[3374, 3375, 3376, 3377, 3378, 3379, 3390],
        table={"caption": [3374], "row_key": [3390],
               "column_header": [3375, 3376, 3377, 3378, 3379],
               "cell_value": [3391, 3392, 3393, 3394], "footnotes": []})
    add("bs", "table-parameter",
        "What ACLR absolute basic limits apply to Category A and Category B Wide Area, Medium Range and Local Area base stations?",
        [("Category A Wide Area: −13 dBm/MHz; Category B Wide Area: −15 dBm/MHz; Medium Range: −25 dBm/MHz; Local Area: −32 dBm/MHz.", [4938, 4940, 4942, 4944])],
        context=[4934, 4935, 4936, 4937, 4939, 4941, 4943],
        table={"caption": [4934], "row_key": [4937, 4939, 4941, 4943],
               "column_header": [4935, 4936], "cell_value": [4938, 4940, 4942, 4944],
               "footnotes": []})
    add("bs", "single-passage",
        "How is reference sensitivity power defined for BS type 1-C versus type 1-H?",
        [("It is the minimum mean received power meeting a throughput requirement for a specified reference measurement channel, measured at the antenna connector for type 1-C and the TAB connector for type 1-H.", [7649])])
    add("bs", "single-passage",
        "What receiver capability does dynamic range measure, and what type and placement of interfering signal are used?",
        [("It measures reception of a wanted signal with an interferer inside the received BS channel bandwidth while meeting a reference-measurement-channel throughput requirement. The interferer is AWGN; the reference point is the antenna connector for type 1-C or TAB connector for type 1-H.", [8048])])
    add("bs", "single-passage",
        "Where does the adjacent-channel-selectivity requirement normally apply, and from which edges is the interfering-signal offset measured?",
        [("It applies outside the Base Station RF Bandwidth or Radio Bandwidth; offsets are measured relative to those bandwidth edges.", [9356])])
    add("bs", "procedure-condition",
        "When must adjacent-channel selectivity also be met inside a non-contiguous-spectrum sub-block gap, and which edges define its offset?",
        [("It also applies inside a sub-block gap at least as wide as the specified NR interfering signal; the offset is measured relative to the sub-block edges inside the gap.", [9357])])
    add("bs", "procedure-condition",
        "When must a multi-band connector meet adjacent-channel selectivity inside an Inter RF Bandwidth gap, and which edges define its offset?",
        [("It applies when the gap is at least as wide as the specified NR interfering signal; offsets are relative to the Base Station RF Bandwidth edges inside that gap.", [9358])])
    add("bs", "single-passage",
        "How do the interferers used for general and narrowband in-band blocking differ for BS type 1-C and type 1-H?",
        [("General blocking uses an NR-signal interferer; narrowband blocking uses an NR signal with one resource block. The wanted signal is received at the antenna connector for type 1-C or TAB connector for type 1-H.", [9457])])
    add("bs", "table-parameter",
        "Which operating bands are exempt from narrowband blocking requirements?",
        [("Narrowband blocking requirements are not applied to n46, n96, n102 or n104.", [9459])])

    add("ul", "procedure-condition",
        "Who determines grant-processing order when MAC must transmit multiple MAC PDUs simultaneously or receives multiple UL grants in coinciding PDCCH occasions?",
        [("The order is left to UE implementation, including coincident occasions on different Serving Cells.", [863])])
    add("ul", "table-parameter",
        "How does the highest ServCellIndex with configured uplink determine the size of the bitmap indicating Power Headroom presence per Serving Cell?",
        [("The bitmap is one octet if that highest index is less than 8; otherwise it is four octets.", [4933])])
    add("ul", "procedure-condition",
        "For a band combination without UE dynamic power sharing support, which other-MAC-entity Power Headroom octets may be omitted, and what exception applies?",
        [("The UE may omit Power Headroom and PCMAX,f,c octets for Serving Cells in the other MAC entity except its PCell. The PCell's reported Power Headroom and PCMAX,f,c values are implementation-dependent.", [4935])])
    add("ul", "procedure-condition",
        "During multi-slot PUSCH transmission, what happens to a slot whose allocated PUSCH symbols are determined to be downlink symbols?",
        [("Transmission on that slot is omitted.", [5412])])
    add("ul", "single-passage",
        "How are uplink HARQ entities allocated across Serving Cells, including supplementary uplink?",
        [("MAC includes a HARQ entity for each Serving Cell with configured uplink, including supplementaryUplink; each entity maintains parallel HARQ processes.", [5458])])
    add("ul", "procedure-condition",
        "Which PDCCH uplink-grant NDI values must MAC ignore when deciding whether NDI toggled relative to the previous transmission?",
        [("It ignores NDI received in all PDCCH uplink grants for its Temporary C-RNTI.", [5494])])
    add("ul", "procedure-condition",
        "With lch-basedPrioritization, how is uplink-grant priority determined and how is a grant carrying no eligible logical-channel data ranked?",
        [("Priority is the highest priority among logical channels with available data multiplexed or eligible to be multiplexed under the mapping restrictions.", [5802]),
         ("A grant with no such data ranks below a grant with eligible logical-channel data and below the priority of the logical channel triggering an SR.", [5802])])
    add("ul", "procedure-condition",
        "How is a configured uplink grant classified if its PUSCH is cancelled by CI-RNTI or a high-PHY-priority PUCCH transmission?",
        [("It is considered a de-prioritized uplink grant.", [5803])])
    add("ul", "procedure-condition",
        "For a dynamic or configured uplink bundle with REPETITION_NUMBER greater than one, how are retransmission count, HARQ process and feedback handled?",
        [("After the first transmission there are REPETITION_NUMBER minus one HARQ retransmissions, using the same HARQ process.", [5829]),
         ("Retransmissions do not wait for feedback from earlier transmissions, and each transmission is a separate uplink grant delivered to the HARQ entity.", [5829])])
    add("ul", "table-parameter",
        "When a PUSCH transmission starts or restarts configuredGrantTimer or cg-RetransmissionTimer, at what exact point does the timer start?",
        [("At the beginning of the first symbol of the PUSCH transmission.", [5894])])
    add("ul", "procedure-condition",
        "Does a UE configured with pusch-TimeDomainAllocationListForMultiPUSCH expect pusch-AggregationFactor to be configured too?",
        [("No. It does not expect pusch-AggregationFactor to be configured.", [6186])])

    add("nas", "procedure-condition",
        "How must a UE respond to an EAP-Request/AKA'-Identity containing AT_PERMANENT_REQ?",
        [("With EAP-Response/AKA'-Client-Error carrying the error code 'unable to process packet'.", [35])])
    add("nas", "multi-evidence",
        "During EAP-AKA' challenge handling, distinguish the responses to failed SNN/AUTN validation, incorrect AUTN sequence number, another error, and absence of a USIM.",
        [("With a USIM present, failed SNN checking or non-acceptance of AUTN produces EAP-response/AKA'-authentication-reject.", [37]),
         ("With a USIM, successful SNN checking but an incorrect AUTN sequence number produces EAP-response/AKA'-synchronization-failure.", [38]),
         ("With a USIM, successful SNN checking and correct sequence number but another error produces EAP-response/AKA'-client-error.", [39]),
         ("Without a USIM, the response is EAP-response/AKA'-client-error.", [40])])
    add("nas", "procedure-condition",
        "If an EAP-request/AKA'-challenge includes AT_RESULT_IND, must the UE echo that attribute in its challenge response?",
        [("The UE may include it in EAP-response/AKA'-challenge; inclusion is optional, not mandatory.", [44])])
    add("nas", "procedure-condition",
        "On receiving AUTHENTICATION REJECT, what immediate signalling, timer and 5GMM-state actions must the UE take?",
        [("Abort any 5GMM signalling procedure, stop T3510, T3517 and T3521 if running, and enter 5GMM-DEREGISTERED.", [293])])
    add("nas", "procedure-condition",
        "During the EAP authentication abnormal-case handling, what happens to T3520 when the UE enters 5GMM-IDLE, for example after a lower-layer failure?",
        [("The UE stops T3520 if it is running. Examples also include release of N1 NAS signalling and an inter-system change in 5GMM-CONNECTED from N1 to S1 mode.", [641])])
    add("nas", "multi-evidence",
        "Which challenge fields establish 5G-core-network authenticity, and how are their checks divided between the ME and USIM?",
        [("The challenge data are RAND, AUTN and ngKSI in AUTHENTICATION REQUEST.", [991]),
         ("The ME checks that ngKSI is not already in use and forwards RAND and AUTN to the USIM for checking.", [992])])
    add("nas", "multi-evidence",
        "For 5G AKA, which immediate AUTHENTICATION FAILURE cause and extra payload distinguish invalid MAC from an out-of-range SQN?",
        [("Invalid MAC in AUTN produces cause #20, 'MAC failure'.", [996]),
         ("An out-of-range SQN produces cause #21, 'synch failure', and the USIM-provided re-synchronization token AUTS.", [1001])])
    add("nas", "procedure-condition",
        "After a 5G-GUTI-to-SUPI mapping check during 5G AKA failure handling, how should the network act for an incorrect mapping versus a correct one?",
        [("For an incorrect mapping, the network should send a new AUTHENTICATION REQUEST; the UE stops T3520 if running and processes the new challenge normally.", [1006]),
         ("For a correct mapping, the network should terminate authentication by sending AUTHENTICATION REJECT.", [1006])])

    add("sl", "single-passage",
        "What link-establishment prerequisite applies before PC5-RRC signalling can begin?",
        [("Its corresponding PC5 unicast link must first be established.", [961])])
    add("sl", "single-passage",
        "How are NR sidelink measurement results obtained and filtered, and which quantity can trigger reporting in this release?",
        [("Measurements use one or more DMRS per PC5-RRC connection as configured by the associated peer UE, and layer-3 filtering is applied before criteria evaluation and reporting. Only NR sidelink RSRP can be configured as trigger and reporting quantity in this release.", [1194])])
    add("sl", "single-passage",
        "Which PC5-RRC connection settings can the sidelink RRC reconfiguration procedure modify?",
        [("It can establish, modify or release sidelink DRBs; reconfigure NR sidelink measurement and reporting; and reconfigure sidelink CSI reference-signal resources and CSI reporting latency bound.", [2087])])
    add("sl", "procedure-condition",
        "Which sources provide NR sidelink communication parameters in RRC_CONNECTED, RRC_IDLE/RRC_INACTIVE and other cases, and what applies during a state transition before new configuration is acquired?",
        [("Use RRCReconfiguration in RRC_CONNECTED, system information in RRC_IDLE/RRC_INACTIVE, and SidelinkPreconfigNR in other cases, if provided.", [2094]),
         ("Continue using the old state's parameters until the new configurations are acquired, then use the new state's parameters.", [2094])])
    add("sl", "procedure-condition",
        "Under what trigger may a UE initiate sidelink UE capability transfer?",
        [("Upon upper-layer indication when it needs additional UE radio-access capability information.", [2884])])
    add("sl", "procedure-condition",
        "For NR sidelink on a configured frequency, what distinguishes in-coverage from out-of-coverage status?",
        [("Detecting at least one cell on that frequency satisfying the S criterion means in-coverage; detecting none satisfying it means out-of-coverage.", [6376])])
    add("sl", "multi-evidence",
        "After selecting a non-serving-frequency cell for sidelink operation, how do the extra reselection processes differ for V2X and NR sidelink?",
        [("V2X requires an additional intra-frequency reselection process to select a better cell on that frequency.", [6378]),
         ("NR sidelink requires an additional reselection process to select a better cell for sidelink operation.", [6379])])
    return result
