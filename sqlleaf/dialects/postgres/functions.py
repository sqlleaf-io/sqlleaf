import logging
import typing as t

from sqlleaf.models.node.base_node import EdgeSubtype

logger = logging.getLogger("sqlleaf")

T = EdgeSubtype.TRANSFORM
A = EdgeSubtype.AGG
W = EdgeSubtype.WINDOW
C = EdgeSubtype.CONDITIONAL
N = None  # not data: configuration, a type, a catalog reference, ...

# Every argument to these functions and operators below is treated as a TRANSFORM, no matter what their position is.
# Rather than store differing length args for each, we simply say "all arguments are TRANSFORM" to keep the code smaller.
# These were verified against a Postgres database and sqlglot's operator classes.
TRANSFORM_ONLY: frozenset[str] = frozenset(
    """
    abbrev abs aclcontains acldefault aclexplode aclinsert aclitemeq aclitemin aclitemout aclremove acos acosd acosh
    add age amvalidate and any_in any_out any_value_transfn anyarray_in anyarray_out anyarray_recv anyarray_send
    anycompatible_in anycompatible_out anycompatiblearray_in anycompatiblearray_out anycompatiblearray_recv
    anycompatiblearray_send anycompatiblemultirange_in anycompatiblemultirange_out anycompatiblenonarray_in
    anycompatiblenonarray_out anycompatiblerange_in anycompatiblerange_out anyelement_in anyelement_out anyenum_in
    anyenum_out anymultirange_in anymultirange_out anynonarray_in anynonarray_out anyrange_in anyrange_out anytextcat
    area areajoinsel areasel array_agg_array_combine array_agg_array_deserialize array_agg_array_finalfn
    array_agg_array_serialize array_agg_array_transfn array_agg_combine array_agg_deserialize array_agg_finalfn
    array_agg_serialize array_agg_transfn array_append array_append_support array_cat array_dims array_eq array_ge
    array_gt array_in array_larger array_le array_lt array_ndims array_ne array_out array_prepend
    array_prepend_support array_recv array_reverse array_send array_shuffle array_smaller array_subscript_handler
    array_subscript_handler_support array_to_tsvector array_typanalyze array_unnest_support arraycontained
    arraycontainedby arraycontains arraycontainsall arraycontjoinsel arraycontsel arrayoverlap arrayoverlaps ascii
    asin asind asinh atan atan2 atan2d atand atanh bernoulli big5_to_euc_tw big5_to_mic big5_to_utf8
    binary_upgrade_add_sub_rel_state binary_upgrade_create_empty_extension binary_upgrade_logical_slot_has_caught_up
    binary_upgrade_replorigin_advance binary_upgrade_set_missing_value binary_upgrade_set_next_array_pg_type_oid
    binary_upgrade_set_next_heap_pg_class_oid binary_upgrade_set_next_heap_relfilenode
    binary_upgrade_set_next_index_pg_class_oid binary_upgrade_set_next_index_relfilenode
    binary_upgrade_set_next_multirange_array_pg_type_oid binary_upgrade_set_next_multirange_pg_type_oid
    binary_upgrade_set_next_pg_authid_oid binary_upgrade_set_next_pg_enum_oid
    binary_upgrade_set_next_pg_tablespace_oid binary_upgrade_set_next_pg_type_oid
    binary_upgrade_set_next_toast_pg_class_oid binary_upgrade_set_next_toast_relfilenode
    binary_upgrade_set_record_init_privs bit bit_count bit_in bit_length bit_out bit_recv bit_send bitand bitcat
    bitcmp biteq bitge bitgt bitle bitlt bitne bitnot bitor bitshiftleft bitshiftright bittypmodin bittypmodout
    bitwiseand bitwiseleftshift bitwisenot bitwiseor bitwiserightshift bitwisexor bitxor bool bool_accum
    bool_accum_inv bool_alltrue bool_anytrue booland_statefunc booleq boolge boolgt boolin boolle boollt boolne
    boolor_statefunc boolout boolrecv boolsend bound_box box box_above box_above_eq box_add box_below box_below_eq
    box_center box_contain box_contain_pt box_contained box_distance box_div box_eq box_ge box_gt box_in box_intersect
    box_le box_left box_lt box_mul box_out box_overabove box_overbelow box_overlap box_overleft box_overright box_recv
    box_right box_same box_send box_sub bpchar bpchar_larger bpchar_pattern_ge bpchar_pattern_gt bpchar_pattern_le
    bpchar_pattern_lt bpchar_smaller bpchar_sortsupport bpcharcmp bpchareq bpcharge bpchargt bpchariclike
    bpcharicnlike bpcharicregexeq bpcharicregexne bpcharin bpcharle bpcharlike bpcharlt bpcharne bpcharnlike bpcharout
    bpcharrecv bpcharregexeq bpcharregexne bpcharsend bpchartypmodin bpchartypmodout brin_bloom_add_value
    brin_bloom_consistent brin_bloom_opcinfo brin_bloom_options brin_bloom_summary_in brin_bloom_summary_out
    brin_bloom_summary_recv brin_bloom_summary_send brin_bloom_union brin_inclusion_add_value
    brin_inclusion_consistent brin_inclusion_opcinfo brin_inclusion_union brin_minmax_add_value brin_minmax_consistent
    brin_minmax_multi_add_value brin_minmax_multi_consistent brin_minmax_multi_distance_date
    brin_minmax_multi_distance_float4 brin_minmax_multi_distance_float8 brin_minmax_multi_distance_inet
    brin_minmax_multi_distance_int2 brin_minmax_multi_distance_int4 brin_minmax_multi_distance_int8
    brin_minmax_multi_distance_interval brin_minmax_multi_distance_macaddr brin_minmax_multi_distance_macaddr8
    brin_minmax_multi_distance_numeric brin_minmax_multi_distance_pg_lsn brin_minmax_multi_distance_tid
    brin_minmax_multi_distance_time brin_minmax_multi_distance_timestamp brin_minmax_multi_distance_timetz
    brin_minmax_multi_distance_uuid brin_minmax_multi_opcinfo brin_minmax_multi_options brin_minmax_multi_summary_in
    brin_minmax_multi_summary_out brin_minmax_multi_summary_recv brin_minmax_multi_summary_send
    brin_minmax_multi_union brin_minmax_opcinfo brin_minmax_union brinhandler broadcast btarraycmp btboolcmp
    btboolskipsupport btbpchar_pattern_cmp btbpchar_pattern_sortsupport btcharcmp btcharskipsupport btequalimage
    btfloat48cmp btfloat4cmp btfloat4sortsupport btfloat84cmp btfloat8cmp btfloat8sortsupport bthandler btint24cmp
    btint28cmp btint2cmp btint2skipsupport btint2sortsupport btint42cmp btint48cmp btint4cmp btint4skipsupport
    btint4sortsupport btint82cmp btint84cmp btint8cmp btint8skipsupport btint8sortsupport btnamecmp btnamesortsupport
    btnametextcmp btoidcmp btoidskipsupport btoidsortsupport btoidvectorcmp btrecordcmp btrecordimagecmp
    bttext_pattern_cmp bttext_pattern_sortsupport bttextcmp bttextnamecmp bttextsortsupport bttidcmp
    btvarstrequalimage bytea bytea_larger bytea_smaller bytea_sortsupport bytea_string_agg_finalfn
    bytea_string_agg_transfn byteacat byteacmp byteaeq byteage byteagt byteain byteale bytealike bytealt byteane
    byteanlike byteaout bytearecv byteasend cardinality casefold cash_cmp cash_div_cash cash_div_flt4 cash_div_flt8
    cash_div_int2 cash_div_int4 cash_div_int8 cash_eq cash_ge cash_gt cash_in cash_le cash_lt cash_mi cash_mul_flt4
    cash_mul_flt8 cash_mul_int2 cash_mul_int4 cash_mul_int8 cash_ne cash_out cash_pl cash_recv cash_send cash_words
    cashlarger cashsmaller cbrt ceil ceiling center char char_length character_length chareq charge chargt charin
    charle charlt charne charout charrecv charsend chr cideq cidin cidout cidr cidr_in cidr_out cidr_recv cidr_send
    cidrecv cidsend circle circle_above circle_add_pt circle_below circle_center circle_contain circle_contain_pt
    circle_contained circle_distance circle_div_pt circle_eq circle_ge circle_gt circle_in circle_le circle_left
    circle_lt circle_mul_pt circle_ne circle_out circle_overabove circle_overbelow circle_overlap circle_overleft
    circle_overright circle_recv circle_right circle_same circle_send circle_sub_pt close_ls close_lseg close_pb
    close_pl close_ps close_sb concat contjoinsel contsel cos cosd cosh cot cotd crc32 crc32c cstring_in cstring_out
    cstring_recv cstring_send cume_dist_final currtid2 cursor_to_xml cursor_to_xmlschema database_to_xml
    database_to_xml_and_xmlschema database_to_xmlschema date date_cmp date_cmp_timestamp date_cmp_timestamptz date_eq
    date_eq_timestamp date_eq_timestamptz date_ge date_ge_timestamp date_ge_timestamptz date_gt date_gt_timestamp
    date_gt_timestamptz date_in date_larger date_le date_le_timestamp date_le_timestamptz date_lt date_lt_timestamp
    date_lt_timestamptz date_mi date_mi_interval date_mii date_ne date_ne_timestamp date_ne_timestamptz date_out
    date_pl_interval date_pli date_recv date_send date_skipsupport date_smaller date_sortsupport datemultirange
    daterange_canonical daterange_subdiff datetime_pl datetimetz_pl dcbrt degrees dense_rank_final dexp diagonal
    diameter dispell_init dispell_lexize dist_bp dist_bs dist_cpoint dist_cpoly dist_lp dist_ls dist_pathp dist_pb
    dist_pc dist_pl dist_polyc dist_polyp dist_ppath dist_ppoly dist_ps dist_sb dist_sl dist_sp div dlog1 dlog10
    domain_in domain_recv dpipe dpow dround dsimple_init dsimple_lexize dsnowball_init dsnowball_lexize dsqrt
    dsynonym_init dsynonym_lexize dtrunc elem_contained_by_multirange elem_contained_by_range
    elem_contained_by_range_support enum_cmp enum_eq enum_first enum_ge enum_gt enum_in enum_larger enum_last enum_le
    enum_lt enum_ne enum_out enum_range enum_recv enum_send enum_smaller eq eqjoinsel eqsel erf erfc euc_cn_to_mic
    euc_cn_to_utf8 euc_jis_2004_to_shift_jis_2004 euc_jis_2004_to_utf8 euc_jp_to_mic euc_jp_to_sjis euc_jp_to_utf8
    euc_kr_to_mic euc_kr_to_utf8 euc_tw_to_big5 euc_tw_to_mic euc_tw_to_utf8 event_trigger_in event_trigger_out exists
    exp factorial family fdw_handler_in fdw_handler_out first_value float4 float48div float48eq float48ge float48gt
    float48le float48lt float48mi float48mul float48ne float48pl float4_accum float4abs float4div float4eq float4ge
    float4gt float4in float4larger float4le float4lt float4mi float4mul float4ne float4out float4pl float4recv
    float4send float4smaller float4um float4up float8 float84div float84eq float84ge float84gt float84le float84lt
    float84mi float84mul float84ne float84pl float8_accum float8_avg float8_combine float8_corr float8_covar_pop
    float8_covar_samp float8_regr_accum float8_regr_avgx float8_regr_avgy float8_regr_combine float8_regr_intercept
    float8_regr_r2 float8_regr_slope float8_regr_sxx float8_regr_sxy float8_regr_syy float8_stddev_pop
    float8_stddev_samp float8_var_pop float8_var_samp float8abs float8div float8eq float8ge float8gt float8in
    float8larger float8le float8lt float8mi float8mul float8ne float8out float8pl float8recv float8send float8smaller
    float8um float8up floor flt4_mul_cash flt8_mul_cash fmgr_c_validator fmgr_internal_validator fmgr_sql_validator
    gamma gb18030_to_utf8 gbk_to_utf8 gcd generate_series generate_series_int4_support generate_series_int8_support
    generate_series_numeric_support generate_series_timestamp_support gin_cmp_prefix gin_cmp_tslexeme
    gin_compare_jsonb gin_consistent_jsonb gin_consistent_jsonb_path gin_extract_jsonb gin_extract_jsonb_path
    gin_extract_jsonb_query gin_extract_jsonb_query_path gin_extract_tsquery gin_extract_tsvector
    gin_triconsistent_jsonb gin_triconsistent_jsonb_path gin_tsquery_consistent gin_tsquery_triconsistent
    ginarrayconsistent ginarrayextract ginarraytriconsistent ginhandler ginqueryarrayextract gist_box_consistent
    gist_box_distance gist_box_penalty gist_box_picksplit gist_box_same gist_box_union gist_circle_compress
    gist_circle_consistent gist_circle_distance gist_point_compress gist_point_consistent gist_point_distance
    gist_point_fetch gist_point_sortsupport gist_poly_compress gist_poly_consistent gist_poly_distance
    gist_translate_cmptype_common gisthandler glob gt gte gtsquery_compress gtsquery_consistent gtsquery_penalty
    gtsquery_picksplit gtsquery_same gtsquery_union gtsvector_compress gtsvector_consistent gtsvector_decompress
    gtsvector_options gtsvector_penalty gtsvector_picksplit gtsvector_same gtsvector_union gtsvectorin gtsvectorout
    has_any_column_privilege has_column_privilege has_database_privilege has_foreign_data_wrapper_privilege
    has_function_privilege has_language_privilege has_largeobject_privilege has_parameter_privilege
    has_schema_privilege has_sequence_privilege has_server_privilege has_table_privilege has_tablespace_privilege
    has_type_privilege hash_aclitem hash_aclitem_extended hash_array hash_array_extended hash_multirange
    hash_multirange_extended hash_numeric hash_numeric_extended hash_range hash_range_extended hash_record
    hash_record_extended hashbool hashboolextended hashbpchar hashbpcharextended hashbytea hashbyteaextended hashchar
    hashcharextended hashcid hashcidextended hashdate hashdateextended hashenum hashenumextended hashfloat4
    hashfloat4extended hashfloat8 hashfloat8extended hashhandler hashinet hashinetextended hashint2 hashint2extended
    hashint4 hashint4extended hashint8 hashint8extended hashmacaddr hashmacaddr8 hashmacaddr8extended
    hashmacaddrextended hashname hashnameextended hashoid hashoidextended hashoidvector hashoidvectorextended hashtext
    hashtextextended hashtid hashtidextended hashvarlena hashvarlenaextended hashxid hashxid8 hashxid8extended
    hashxidextended heap_tableam_handler height host hostmask iclikejoinsel iclikesel icnlikejoinsel icnlikesel
    icregexeqjoinsel icregexeqsel icregexnejoinsel icregexnesel ilike in_range index_am_handler_in
    index_am_handler_out inet_gist_compress inet_gist_consistent inet_gist_fetch inet_gist_penalty inet_gist_picksplit
    inet_gist_same inet_gist_union inet_in inet_merge inet_out inet_recv inet_same_family inet_send inet_spg_choose
    inet_spg_config inet_spg_inner_consistent inet_spg_leaf_consistent inet_spg_picksplit inetand inetmi inetmi_int8
    inetnot inetor inetpl initcap int2 int24div int24eq int24ge int24gt int24le int24lt int24mi int24mul int24ne
    int24pl int28div int28eq int28ge int28gt int28le int28lt int28mi int28mul int28ne int28pl int2_accum
    int2_accum_inv int2_avg_accum int2_avg_accum_inv int2_mul_cash int2_sum int2abs int2and int2div int2eq int2ge
    int2gt int2in int2int4_sum int2larger int2le int2lt int2mi int2mod int2mul int2ne int2not int2or int2out int2pl
    int2recv int2send int2shl int2shr int2smaller int2um int2up int2vectorin int2vectorout int2vectorrecv
    int2vectorsend int2xor int4 int42div int42eq int42ge int42gt int42le int42lt int42mi int42mul int42ne int42pl
    int48div int48eq int48ge int48gt int48le int48lt int48mi int48mul int48ne int48pl int4_accum int4_accum_inv
    int4_avg_accum int4_avg_accum_inv int4_avg_combine int4_mul_cash int4_sum int4abs int4and int4div int4eq int4ge
    int4gt int4in int4inc int4larger int4le int4lt int4mi int4mod int4mul int4multirange int4ne int4not int4or int4out
    int4pl int4range_canonical int4range_subdiff int4recv int4send int4shl int4shr int4smaller int4um int4up int4xor
    int8 int82div int82eq int82ge int82gt int82le int82lt int82mi int82mul int82ne int82pl int84div int84eq int84ge
    int84gt int84le int84lt int84mi int84mul int84ne int84pl int8_accum int8_accum_inv int8_avg int8_avg_accum
    int8_avg_accum_inv int8_avg_combine int8_avg_deserialize int8_avg_serialize int8_mul_cash int8_sum int8abs int8and
    int8dec int8dec_any int8div int8eq int8ge int8gt int8in int8inc int8inc_any int8inc_float8_float8 int8inc_support
    int8larger int8le int8lt int8mi int8mod int8mul int8multirange int8ne int8not int8or int8out int8pl int8pl_inet
    int8range_canonical int8range_subdiff int8recv int8send int8shl int8shr int8smaller int8um int8up int8xor intdiv
    integer_pl_date inter_lb inter_sb inter_sl internal_in internal_out interval interval_avg interval_avg_accum
    interval_avg_accum_inv interval_avg_combine interval_avg_deserialize interval_avg_serialize interval_cmp
    interval_div interval_eq interval_ge interval_gt interval_hash interval_hash_extended interval_in interval_larger
    interval_le interval_lt interval_mi interval_mul interval_ne interval_out interval_pl interval_pl_date
    interval_pl_time interval_pl_timestamp interval_pl_timestamptz interval_pl_timetz interval_recv interval_send
    interval_smaller interval_sum interval_support interval_um intervaltypmodin intervaltypmodout isclosed isempty
    isfinite ishorizontal iso8859_1_to_utf8 iso8859_to_utf8 iso_to_koi8r iso_to_mic iso_to_win1251 iso_to_win866
    isopen isparallel isperp isvertical johab_to_utf8 json_agg_finalfn json_agg_strict_transfn json_agg_transfn
    json_array_elements json_array_elements_text json_array_length json_build_array json_build_object json_each
    json_each_text json_in json_object json_object_agg_finalfn json_object_agg_strict_transfn json_object_agg_transfn
    json_object_agg_unique_strict_transfn json_object_agg_unique_transfn json_object_keys json_out
    json_populate_record json_populate_recordset json_recv json_send json_to_record json_to_recordset json_typeof
    jsonb_agg_finalfn jsonb_agg_strict_transfn jsonb_agg_transfn jsonb_array_elements jsonb_array_elements_text
    jsonb_array_length jsonb_build_array jsonb_build_object jsonb_cmp jsonb_concat jsonb_contained jsonb_contains
    jsonb_each jsonb_each_text jsonb_eq jsonb_ge jsonb_gt jsonb_hash jsonb_hash_extended jsonb_in jsonb_le jsonb_lt
    jsonb_ne jsonb_object jsonb_object_agg_finalfn jsonb_object_agg_strict_transfn jsonb_object_agg_transfn
    jsonb_object_agg_unique_strict_transfn jsonb_object_agg_unique_transfn jsonb_object_keys jsonb_out
    jsonb_path_exists_opr jsonb_path_match_opr jsonb_populate_record jsonb_populate_record_valid
    jsonb_populate_recordset jsonb_pretty jsonb_recv jsonb_send jsonb_subscript_handler jsonb_to_record
    jsonb_to_recordset jsonb_typeof jsonbcontains jsonpath_in jsonpath_out jsonpath_recv jsonpath_send justify_days
    justify_hours justify_interval koi8r_to_iso koi8r_to_mic koi8r_to_utf8 koi8r_to_win1251 koi8r_to_win866
    koi8u_to_utf8 language_handler_in language_handler_out last_value latin1_to_mic latin2_to_mic latin2_to_win1250
    latin3_to_mic latin4_to_mic lcm lgamma like like_escape likejoinsel likesel line line_distance line_eq
    line_horizontal line_in line_interpt line_intersect line_out line_parallel line_perp line_recv line_send
    line_vertical ln lo_close lo_creat lo_create lo_export lo_from_bytea lo_get lo_import lo_lseek lo_lseek64 lo_open
    lo_put lo_tell lo_tell64 lo_truncate lo_truncate64 lo_unlink log log10 loread lower lower_inc lower_inf lowrite
    lseg lseg_center lseg_distance lseg_eq lseg_ge lseg_gt lseg_horizontal lseg_in lseg_interpt lseg_intersect lseg_le
    lseg_length lseg_lt lseg_ne lseg_out lseg_parallel lseg_perp lseg_recv lseg_send lseg_vertical lt lte macaddr
    macaddr8 macaddr8_and macaddr8_cmp macaddr8_eq macaddr8_ge macaddr8_gt macaddr8_in macaddr8_le macaddr8_lt
    macaddr8_ne macaddr8_not macaddr8_or macaddr8_out macaddr8_recv macaddr8_send macaddr8_set7bit macaddr_and
    macaddr_cmp macaddr_eq macaddr_ge macaddr_gt macaddr_in macaddr_le macaddr_lt macaddr_ne macaddr_not macaddr_or
    macaddr_out macaddr_recv macaddr_send macaddr_sortsupport make_date make_interval make_time make_timestamp
    make_timestamptz makeaclitem masklen matchingjoinsel matchingsel md5 mic_to_big5 mic_to_euc_cn mic_to_euc_jp
    mic_to_euc_kr mic_to_euc_tw mic_to_iso mic_to_koi8r mic_to_latin1 mic_to_latin2 mic_to_latin3 mic_to_latin4
    mic_to_sjis mic_to_win1250 mic_to_win1251 mic_to_win866 min_scale mod mode_final money mul mul_d_interval
    multirange multirange_adjacent_multirange multirange_adjacent_range multirange_after_multirange
    multirange_after_range multirange_agg_finalfn multirange_agg_transfn multirange_before_multirange
    multirange_before_range multirange_cmp multirange_contained_by_multirange multirange_contained_by_range
    multirange_contains_elem multirange_contains_multirange multirange_contains_range multirange_eq multirange_ge
    multirange_gist_compress multirange_gist_consistent multirange_gt multirange_in multirange_intersect
    multirange_intersect_agg_transfn multirange_le multirange_lt multirange_minus multirange_ne multirange_out
    multirange_overlaps_multirange multirange_overlaps_range multirange_overleft_multirange multirange_overleft_range
    multirange_overright_multirange multirange_overright_range multirange_recv multirange_send multirange_typanalyze
    multirange_union multirangesel mxid_age name nameconcatoid nameeq nameeqtext namege namegetext namegt namegttext
    nameiclike nameicnlike nameicregexeq nameicregexne namein namele nameletext namelike namelt namelttext namene
    namenetext namenlike nameout namerecv nameregexeq nameregexne namesend neg neq neqjoinsel neqsel netmask network
    network_cmp network_eq network_ge network_gt network_larger network_le network_lt network_ne network_overlap
    network_smaller network_sortsupport network_sub network_subeq network_subset_support network_sup network_supeq
    networkjoinsel networksel nlikejoinsel nlikesel not notlike npoints nullsafeeq nullsafeneq num_nonnulls num_nulls
    numeric numeric_abs numeric_accum numeric_accum_inv numeric_add numeric_avg numeric_avg_accum numeric_avg_combine
    numeric_avg_deserialize numeric_avg_serialize numeric_cmp numeric_combine numeric_deserialize numeric_div
    numeric_div_trunc numeric_eq numeric_exp numeric_ge numeric_gt numeric_in numeric_inc numeric_larger numeric_le
    numeric_ln numeric_log numeric_lt numeric_mod numeric_mul numeric_ne numeric_out numeric_pl_pg_lsn
    numeric_poly_avg numeric_poly_combine numeric_poly_deserialize numeric_poly_serialize numeric_poly_stddev_pop
    numeric_poly_stddev_samp numeric_poly_sum numeric_poly_var_pop numeric_poly_var_samp numeric_power numeric_recv
    numeric_send numeric_serialize numeric_smaller numeric_sortsupport numeric_sqrt numeric_stddev_pop
    numeric_stddev_samp numeric_sub numeric_sum numeric_support numeric_uminus numeric_uplus numeric_var_pop
    numeric_var_samp numerictypmodin numerictypmodout nummultirange numnode numrange_subdiff octet_length oid oideq
    oidge oidgt oidin oidlarger oidle oidlt oidne oidout oidrecv oidsend oidsmaller oidvectoreq oidvectorge
    oidvectorgt oidvectorin oidvectorle oidvectorlt oidvectorne oidvectorout oidvectorrecv oidvectorsend
    oidvectortypes on_pb on_pl on_ppath on_ps on_sb on_sl or ordered_set_transition ordered_set_transition_multi
    overlaps path path_add path_add_pt path_contain_pt path_distance path_div_pt path_in path_inter path_length
    path_mul_pt path_n_eq path_n_ge path_n_gt path_n_le path_n_lt path_npoints path_out path_recv path_send
    path_sub_pt pclose percent_rank_final percentile_cont_float8_final percentile_cont_float8_multi_final
    percentile_cont_interval_final percentile_cont_interval_multi_final percentile_disc_final
    percentile_disc_multi_final pg_advisory_lock pg_advisory_lock_shared pg_advisory_unlock pg_advisory_unlock_shared
    pg_advisory_xact_lock pg_advisory_xact_lock_shared pg_backup_start pg_backup_stop pg_blocking_pids
    pg_cancel_backend pg_char_to_encoding pg_clear_attribute_stats pg_clear_relation_stats pg_collation_actual_version
    pg_collation_for pg_collation_is_visible pg_column_compression pg_column_size pg_column_toast_chunk_id
    pg_conversion_is_visible pg_copy_logical_replication_slot pg_copy_physical_replication_slot
    pg_create_logical_replication_slot pg_create_physical_replication_slot pg_create_restore_point pg_current_logfile
    pg_database_collation_actual_version pg_database_size pg_ddl_command_in pg_ddl_command_out pg_ddl_command_recv
    pg_ddl_command_send pg_dependencies_in pg_dependencies_out pg_dependencies_recv pg_dependencies_send
    pg_describe_object pg_drop_replication_slot pg_encoding_max_length pg_encoding_to_char pg_extension_update_paths
    pg_filenode_relation pg_function_is_visible pg_get_acl pg_get_constraintdef pg_get_expr
    pg_get_function_arg_default pg_get_function_arguments pg_get_function_identity_arguments pg_get_function_result
    pg_get_function_sqlbody pg_get_functiondef pg_get_indexdef pg_get_multixact_members pg_get_object_address
    pg_get_partition_constraintdef pg_get_partkeydef pg_get_publication_tables pg_get_ruledef pg_get_serial_sequence
    pg_get_statisticsobjdef pg_get_statisticsobjdef_columns pg_get_statisticsobjdef_expressions pg_get_triggerdef
    pg_get_userbyid pg_has_role pg_identify_object pg_identify_object_as_address pg_indexam_has_property
    pg_indexam_progress_phasename pg_input_error_info pg_input_is_valid pg_is_other_temp_schema
    pg_isolation_test_session_is_blocked pg_log_backend_memory_contexts pg_logical_emit_message
    pg_logical_slot_get_binary_changes pg_logical_slot_get_changes pg_logical_slot_peek_binary_changes
    pg_logical_slot_peek_changes pg_ls_dir pg_ls_replslotdir pg_ls_tmpdir pg_lsn pg_lsn_cmp pg_lsn_eq pg_lsn_ge
    pg_lsn_gt pg_lsn_hash pg_lsn_hash_extended pg_lsn_in pg_lsn_larger pg_lsn_le pg_lsn_lt pg_lsn_mi pg_lsn_mii
    pg_lsn_ne pg_lsn_out pg_lsn_pli pg_lsn_recv pg_lsn_send pg_lsn_smaller pg_mcv_list_in pg_mcv_list_items
    pg_mcv_list_out pg_mcv_list_recv pg_mcv_list_send pg_ndistinct_in pg_ndistinct_out pg_ndistinct_recv
    pg_ndistinct_send pg_node_tree_in pg_node_tree_out pg_node_tree_recv pg_node_tree_send pg_notify
    pg_opclass_is_visible pg_operator_is_visible pg_opfamily_is_visible pg_options_to_table pg_promote
    pg_read_binary_file pg_read_file pg_replication_origin_advance pg_replication_origin_create
    pg_replication_origin_drop pg_replication_origin_oid pg_replication_origin_progress
    pg_replication_origin_session_progress pg_replication_origin_session_setup pg_replication_origin_xact_setup
    pg_replication_slot_advance pg_restore_attribute_stats pg_restore_relation_stats pg_safe_snapshot_blocking_pids
    pg_sequence_parameters pg_settings_get_flags pg_size_bytes pg_size_pretty pg_sleep_for pg_sleep_until
    pg_snapshot_in pg_snapshot_out pg_snapshot_recv pg_snapshot_send pg_snapshot_xip pg_snapshot_xmax pg_snapshot_xmin
    pg_split_walfile_name pg_stat_file pg_stat_get_activity pg_stat_get_analyze_count pg_stat_get_autoanalyze_count
    pg_stat_get_autovacuum_count pg_stat_get_backend_activity pg_stat_get_backend_activity_start
    pg_stat_get_backend_client_addr pg_stat_get_backend_client_port pg_stat_get_backend_dbid pg_stat_get_backend_io
    pg_stat_get_backend_pid pg_stat_get_backend_start pg_stat_get_backend_subxact pg_stat_get_backend_userid
    pg_stat_get_backend_wait_event pg_stat_get_backend_wait_event_type pg_stat_get_backend_wal
    pg_stat_get_backend_xact_start pg_stat_get_blocks_fetched pg_stat_get_blocks_hit pg_stat_get_db_active_time
    pg_stat_get_db_blk_read_time pg_stat_get_db_blk_write_time pg_stat_get_db_blocks_fetched pg_stat_get_db_blocks_hit
    pg_stat_get_db_checksum_failures pg_stat_get_db_checksum_last_failure pg_stat_get_db_conflict_all
    pg_stat_get_db_conflict_bufferpin pg_stat_get_db_conflict_lock pg_stat_get_db_conflict_logicalslot
    pg_stat_get_db_conflict_snapshot pg_stat_get_db_conflict_startup_deadlock pg_stat_get_db_conflict_tablespace
    pg_stat_get_db_deadlocks pg_stat_get_db_idle_in_transaction_time pg_stat_get_db_numbackends
    pg_stat_get_db_parallel_workers_launched pg_stat_get_db_parallel_workers_to_launch pg_stat_get_db_session_time
    pg_stat_get_db_sessions pg_stat_get_db_sessions_abandoned pg_stat_get_db_sessions_fatal
    pg_stat_get_db_sessions_killed pg_stat_get_db_stat_reset_time pg_stat_get_db_temp_bytes pg_stat_get_db_temp_files
    pg_stat_get_db_tuples_deleted pg_stat_get_db_tuples_fetched pg_stat_get_db_tuples_inserted
    pg_stat_get_db_tuples_returned pg_stat_get_db_tuples_updated pg_stat_get_db_xact_commit
    pg_stat_get_db_xact_rollback pg_stat_get_dead_tuples pg_stat_get_function_calls pg_stat_get_function_self_time
    pg_stat_get_function_total_time pg_stat_get_ins_since_vacuum pg_stat_get_last_analyze_time
    pg_stat_get_last_autoanalyze_time pg_stat_get_last_autovacuum_time pg_stat_get_last_vacuum_time
    pg_stat_get_lastscan pg_stat_get_live_tuples pg_stat_get_mod_since_analyze pg_stat_get_numscans
    pg_stat_get_progress_info pg_stat_get_replication_slot pg_stat_get_subscription pg_stat_get_subscription_stats
    pg_stat_get_total_analyze_time pg_stat_get_total_autoanalyze_time pg_stat_get_total_autovacuum_time
    pg_stat_get_total_vacuum_time pg_stat_get_tuples_deleted pg_stat_get_tuples_fetched pg_stat_get_tuples_hot_updated
    pg_stat_get_tuples_inserted pg_stat_get_tuples_newpage_updated pg_stat_get_tuples_returned
    pg_stat_get_tuples_updated pg_stat_get_vacuum_count pg_stat_get_xact_blocks_fetched pg_stat_get_xact_blocks_hit
    pg_stat_get_xact_function_calls pg_stat_get_xact_function_self_time pg_stat_get_xact_function_total_time
    pg_stat_get_xact_numscans pg_stat_get_xact_tuples_deleted pg_stat_get_xact_tuples_fetched
    pg_stat_get_xact_tuples_hot_updated pg_stat_get_xact_tuples_inserted pg_stat_get_xact_tuples_newpage_updated
    pg_stat_get_xact_tuples_returned pg_stat_get_xact_tuples_updated pg_stat_have_stats pg_stat_reset_backend_stats
    pg_stat_reset_replication_slot pg_stat_reset_shared pg_stat_reset_single_function_counters
    pg_stat_reset_single_table_counters pg_stat_reset_slru pg_stat_reset_subscription_stats
    pg_statistics_obj_is_visible pg_table_is_visible pg_tablespace_databases pg_tablespace_location pg_tablespace_size
    pg_terminate_backend pg_try_advisory_lock pg_try_advisory_lock_shared pg_try_advisory_xact_lock
    pg_try_advisory_xact_lock_shared pg_ts_config_is_visible pg_ts_dict_is_visible pg_ts_parser_is_visible
    pg_ts_template_is_visible pg_type_is_visible pg_typeof pg_visible_in_snapshot pg_wal_lsn_diff
    pg_wal_summary_contents pg_walfile_name pg_walfile_name_offset pg_xact_commit_timestamp
    pg_xact_commit_timestamp_origin pg_xact_status plpgsql_inline_handler plpgsql_validator point point_above
    point_add point_below point_distance point_div point_eq point_horiz point_in point_left point_mul point_ne
    point_out point_recv point_right point_send point_sub point_vert poly_above poly_below poly_center poly_contain
    poly_contain_pt poly_contained poly_distance poly_in poly_left poly_npoints poly_out poly_overabove poly_overbelow
    poly_overlap poly_overleft poly_overright poly_recv poly_right poly_same poly_send polygon popen pos
    positionjoinsel positionsel postgresql_fdw_validator pow power prefixjoinsel prefixsel prsd_end prsd_headline
    prsd_lextype prsd_nexttoken prsd_start pt_contained_circle pt_contained_poly query_to_xml
    query_to_xml_and_xmlschema query_to_xmlschema querytree quote_ident quote_literal quote_nullable radians radius
    range_adjacent range_adjacent_multirange range_after range_after_multirange range_agg_finalfn range_agg_transfn
    range_before range_before_multirange range_cmp range_contained_by range_contained_by_multirange range_contains
    range_contains_elem range_contains_elem_support range_contains_multirange range_eq range_ge range_gist_consistent
    range_gist_penalty range_gist_picksplit range_gist_same range_gist_union range_gt range_in range_intersect
    range_intersect_agg_transfn range_le range_lt range_merge range_minus range_ne range_out range_overlaps
    range_overlaps_multirange range_overleft range_overleft_multirange range_overright range_overright_multirange
    range_recv range_send range_sortsupport range_typanalyze range_union rangesel rank_final
    raw_array_subscript_handler record_eq record_ge record_gt record_image_eq record_image_ge record_image_gt
    record_image_le record_image_lt record_image_ne record_in record_larger record_le record_lt record_ne record_out
    record_recv record_send record_smaller regclass regclassin regclassrecv regcollationin regcollationrecv
    regconfigin regconfigrecv regdictionaryin regdictionaryrecv regexeqjoinsel regexeqsel regexnejoinsel regexnesel
    regexpilike regexplike regnamespacein regnamespacerecv regoperatorin regoperatorrecv regoperin regoperrecv
    regprocedurein regprocedurerecv regprocin regprocrecv regrolein regrolerecv regtypein regtyperecv reverse row
    row_security_active satisfies_hash_partition scalargejoinsel scalargesel scalargtjoinsel scalargtsel
    scalarlejoinsel scalarlesel scalarltjoinsel scalarltsel scale schema_to_xml schema_to_xml_and_xmlschema
    schema_to_xmlschema sha224 sha256 sha384 sha512 shell_in shell_out shift_jis_2004_to_euc_jis_2004
    shift_jis_2004_to_utf8 sign similar_escape similar_to_escape similarto sin sind sinh sjis_to_euc_jp sjis_to_mic
    sjis_to_utf8 slope spg_bbox_quad_config spg_box_quad_choose spg_box_quad_config spg_box_quad_inner_consistent
    spg_box_quad_leaf_consistent spg_box_quad_picksplit spg_kd_choose spg_kd_config spg_kd_inner_consistent
    spg_kd_picksplit spg_poly_quad_compress spg_quad_choose spg_quad_config spg_quad_inner_consistent
    spg_quad_leaf_consistent spg_quad_picksplit spg_range_quad_choose spg_range_quad_config
    spg_range_quad_inner_consistent spg_range_quad_leaf_consistent spg_range_quad_picksplit spg_text_choose
    spg_text_config spg_text_inner_consistent spg_text_leaf_consistent spg_text_picksplit spghandler sqrt
    string_agg_combine string_agg_deserialize string_agg_finalfn string_agg_serialize string_agg_transfn strip sub
    system table_am_handler_in table_am_handler_out tan tand tanh text text_ge text_gt text_larger text_le text_lt
    text_pattern_ge text_pattern_gt text_pattern_le text_pattern_lt text_smaller text_starts_with_support textanycat
    textcat texteq texteqname textgename textgtname texticlike texticlike_support texticnlike texticregexeq
    texticregexeq_support texticregexne textin textlen textlename textlike textlike_support textltname textne
    textnename textnlike textout textrecv textregexeq textregexeq_support textregexne textsend thesaurus_init
    thesaurus_lexize tideq tidge tidgt tidin tidlarger tidle tidlt tidne tidout tidrecv tidsend tidsmaller time
    time_cmp time_eq time_ge time_gt time_hash time_hash_extended time_in time_larger time_le time_lt time_mi_interval
    time_mi_time time_ne time_out time_pl_interval time_recv time_send time_smaller time_support timedate_pl timestamp
    timestamp_cmp timestamp_cmp_date timestamp_cmp_timestamptz timestamp_eq timestamp_eq_date timestamp_eq_timestamptz
    timestamp_ge timestamp_ge_date timestamp_ge_timestamptz timestamp_gt timestamp_gt_date timestamp_gt_timestamptz
    timestamp_hash timestamp_hash_extended timestamp_in timestamp_larger timestamp_le timestamp_le_date
    timestamp_le_timestamptz timestamp_lt timestamp_lt_date timestamp_lt_timestamptz timestamp_mi
    timestamp_mi_interval timestamp_ne timestamp_ne_date timestamp_ne_timestamptz timestamp_out timestamp_pl_interval
    timestamp_recv timestamp_send timestamp_skipsupport timestamp_smaller timestamp_sortsupport timestamp_support
    timestamptypmodin timestamptypmodout timestamptz timestamptz_cmp timestamptz_cmp_date timestamptz_cmp_timestamp
    timestamptz_eq timestamptz_eq_date timestamptz_eq_timestamp timestamptz_ge timestamptz_ge_date
    timestamptz_ge_timestamp timestamptz_gt timestamptz_gt_date timestamptz_gt_timestamp timestamptz_hash
    timestamptz_hash_extended timestamptz_in timestamptz_larger timestamptz_le timestamptz_le_date
    timestamptz_le_timestamp timestamptz_lt timestamptz_lt_date timestamptz_lt_timestamp timestamptz_mi
    timestamptz_mi_interval timestamptz_ne timestamptz_ne_date timestamptz_ne_timestamp timestamptz_out
    timestamptz_pl_interval timestamptz_recv timestamptz_send timestamptz_smaller timestamptztypmodin
    timestamptztypmodout timetypmodin timetypmodout timetz timetz_cmp timetz_eq timetz_ge timetz_gt timetz_hash
    timetz_hash_extended timetz_in timetz_larger timetz_le timetz_lt timetz_mi_interval timetz_ne timetz_out
    timetz_pl_interval timetz_recv timetz_send timetz_smaller timetzdate_pl timetztypmodin timetztypmodout to_bin
    to_hex to_json to_jsonb to_oct to_regclass to_regcollation to_regnamespace to_regoper to_regoperator to_regproc
    to_regprocedure to_regrole to_regtype to_regtypemod trigger_in trigger_out trim_scale ts_match_qv ts_match_tq
    ts_match_tt ts_match_vq ts_parse ts_rewrite ts_stat ts_token_type ts_typanalyze tsm_handler_in tsm_handler_out
    tsmatchjoinsel tsmatchsel tsmultirange tsq_mcontained tsq_mcontains tsquery_and tsquery_cmp tsquery_eq tsquery_ge
    tsquery_gt tsquery_le tsquery_lt tsquery_ne tsquery_not tsquery_or tsqueryin tsqueryout tsqueryrecv tsquerysend
    tsrange_subdiff tstzmultirange tstzrange_subdiff tsvector_cmp tsvector_concat tsvector_eq tsvector_ge tsvector_gt
    tsvector_le tsvector_lt tsvector_ne tsvector_to_array tsvectorin tsvectorout tsvectorrecv tsvectorsend
    txid_snapshot_in txid_snapshot_out txid_snapshot_recv txid_snapshot_send txid_snapshot_xip txid_snapshot_xmax
    txid_snapshot_xmin txid_status txid_visible_in_snapshot uhc_to_utf8 unicode_assigned unistr unknownin unknownout
    unknownrecv unknownsend upper upper_inc upper_inf utf8_to_big5 utf8_to_euc_cn utf8_to_euc_jis_2004 utf8_to_euc_jp
    utf8_to_euc_kr utf8_to_euc_tw utf8_to_gb18030 utf8_to_gbk utf8_to_iso8859 utf8_to_iso8859_1 utf8_to_johab
    utf8_to_koi8r utf8_to_koi8u utf8_to_shift_jis_2004 utf8_to_sjis utf8_to_uhc utf8_to_win uuid_cmp uuid_eq
    uuid_extract_timestamp uuid_extract_version uuid_ge uuid_gt uuid_hash uuid_hash_extended uuid_in uuid_le uuid_lt
    uuid_ne uuid_out uuid_recv uuid_send uuid_skipsupport uuid_sortsupport varbit varbit_in varbit_out varbit_recv
    varbit_send varbit_support varbitcmp varbiteq varbitge varbitgt varbitle varbitlt varbitne varbittypmodin
    varbittypmodout varchar varchar_support varcharin varcharout varcharrecv varcharsend varchartypmodin
    varchartypmodout void_in void_out void_recv void_send width win1250_to_latin2 win1250_to_mic win1251_to_iso
    win1251_to_koi8r win1251_to_mic win1251_to_win866 win866_to_iso win866_to_koi8r win866_to_mic win866_to_win1251
    win_to_utf8 window_cume_dist_support window_dense_rank_support window_ntile_support window_percent_rank_support
    window_rank_support window_row_number_support xid xid8_larger xid8_smaller xid8cmp xid8eq xid8ge xid8gt xid8in
    xid8le xid8lt xid8ne xid8out xid8recv xid8send xideq xideqint4 xidin xidneq xidneqint4 xidout xidrecv xidsend xml
    xml_in xml_is_well_formed xml_is_well_formed_content xml_is_well_formed_document xml_out xml_recv xml_send
    xmlattributes xmlcomment xmlconcat xmlconcat2 xmlforest xmltext xmlvalidate xor
""".split()
)

# Functions that take no arguments, e.g. `current_user`. Registered as (name, 0) in FUNCTIONS.
NO_ARG_FUNCTIONS: tuple[str, ...] = tuple(
    """

    RI_FKey_cascade_del RI_FKey_cascade_upd RI_FKey_check_ins RI_FKey_check_upd RI_FKey_noaction_del
    RI_FKey_noaction_upd RI_FKey_restrict_del RI_FKey_restrict_upd RI_FKey_setdefault_del RI_FKey_setdefault_upd
    RI_FKey_setnull_del RI_FKey_setnull_upd clock_timestamp cume_dist current_catalog current_database current_date
    current_query current_role current_schema current_time current_timestamp current_user datemultirange dense_rank
    gen_random_uuid get_current_ts_config getdatabaseencoding getpgusername icu_unicode_version inet_client_addr
    inet_client_port inet_server_addr inet_server_port int4multirange int8multirange json_build_array
    json_build_object jsonb_build_array jsonb_build_object lastval localtime localtimestamp merge_action now
    nummultirange percent_rank pg_advisory_unlock_all pg_available_extension_versions pg_available_extensions
    pg_available_wal_summaries pg_backend_pid pg_client_encoding pg_conf_load_time pg_config pg_control_checkpoint
    pg_control_init pg_control_recovery pg_control_system pg_current_logfile pg_current_snapshot
    pg_current_wal_flush_lsn pg_current_wal_insert_lsn pg_current_wal_lsn pg_current_xact_id
    pg_current_xact_id_if_assigned pg_cursor pg_event_trigger_ddl_commands pg_event_trigger_dropped_objects
    pg_event_trigger_table_rewrite_oid pg_event_trigger_table_rewrite_reason pg_export_snapshot pg_get_aios
    pg_get_backend_memory_contexts pg_get_catalog_foreign_keys pg_get_keywords pg_get_loaded_modules
    pg_get_replication_slots pg_get_shmem_allocations pg_get_shmem_allocations_numa pg_get_wait_events
    pg_get_wal_replay_pause_state pg_get_wal_resource_managers pg_get_wal_summarizer_state pg_hba_file_rules
    pg_ident_file_mappings pg_is_in_recovery pg_is_wal_replay_paused pg_jit_available pg_last_committed_xact
    pg_last_wal_receive_lsn pg_last_wal_replay_lsn pg_last_xact_replay_timestamp pg_listening_channels pg_lock_status
    pg_log_standby_snapshot pg_ls_archive_statusdir pg_ls_logdir pg_ls_logicalmapdir pg_ls_logicalsnapdir
    pg_ls_summariesdir pg_ls_tmpdir pg_ls_waldir pg_my_temp_schema pg_notification_queue_usage pg_numa_available
    pg_postmaster_start_time pg_prepared_statement pg_prepared_xact pg_reload_conf
    pg_replication_origin_session_is_setup pg_replication_origin_session_reset pg_replication_origin_xact_reset
    pg_rotate_logfile pg_show_all_file_settings pg_show_all_settings pg_show_replication_origin_status
    pg_stat_clear_snapshot pg_stat_force_next_flush pg_stat_get_archiver pg_stat_get_backend_idset
    pg_stat_get_bgwriter_buf_written_clean pg_stat_get_bgwriter_maxwritten_clean pg_stat_get_bgwriter_stat_reset_time
    pg_stat_get_buf_alloc pg_stat_get_checkpointer_buffers_written pg_stat_get_checkpointer_num_performed
    pg_stat_get_checkpointer_num_requested pg_stat_get_checkpointer_num_timed
    pg_stat_get_checkpointer_restartpoints_performed pg_stat_get_checkpointer_restartpoints_requested
    pg_stat_get_checkpointer_restartpoints_timed pg_stat_get_checkpointer_slru_written
    pg_stat_get_checkpointer_stat_reset_time pg_stat_get_checkpointer_sync_time pg_stat_get_checkpointer_write_time
    pg_stat_get_io pg_stat_get_recovery_prefetch pg_stat_get_slru pg_stat_get_snapshot_timestamp pg_stat_get_wal
    pg_stat_get_wal_receiver pg_stat_get_wal_senders pg_stat_reset pg_stop_making_pinned_objects pg_switch_wal
    pg_sync_replication_slots pg_timezone_abbrevs_abbrevs pg_timezone_abbrevs_zone pg_timezone_names pg_trigger_depth
    pg_wal_replay_pause pg_wal_replay_resume pi plpgsql_call_handler random rank row_number session_user
    statement_timestamp suppress_redundant_updates_trigger system_user timeofday transaction_timestamp tsmultirange
    tstzmultirange tsvector_update_trigger tsvector_update_trigger_column txid_current txid_current_if_assigned
    txid_current_snapshot unicode_version unique_key_recheck user uuidv4 uuidv7 version
""".split()
)

# Functions whose last declared argument repeats for any extra arguments
VARIADIC_FUNCTIONS: frozenset[str] = frozenset(
    """
    coalesce concat_ws format greatest json_extract_path json_extract_path_text jsonb_delete jsonb_extract_path
    jsonb_extract_path_text least xmlelement
""".split()
)

# Every function and operator that has an argument which is not TRANSFORM. It is keyed by (name, number of arguments).
# sqlglot node, e.g. `CAST(a AS int)` and `a::int` are exp.Cast with the children (a, DataType), so ("cast", 2).
FUNCTIONS: dict[tuple[str, int], t.Sequence[EdgeSubtype | None]] = {
    **{(name, 0): [] for name in NO_ARG_FUNCTIONS},
    # operator
    ("escape", 2): [T, N],
    ("collate", 2): [T, N],
    ("is", 2): [T, N],
    ("jsonextract", 2): [T, N],
    ("jsonextractscalar", 2): [T, N],
    ("jsonbextract", 2): [T, N],
    ("jsonbextractscalar", 2): [T, N],
    ("jsonbdeleteatpath", 2): [T, N],
    ("jsonbpathexists", 2): [T, N],
    ("jsonbcontainstopkey", 2): [T, N],
    ("jsonbcontainsanytopkeys", 2): [T, N],
    ("jsonbcontainsalltopkeys", 2): [T, N],
    # syntax
    ("cast", 2): [T, N],
    ("try_cast", 2): [T, N],
    ("trim", 1): [T],
    ("trim", 2): [T, N],
    ("at time zone", 2): [T, N],
    ("unnest", 2): [T, N],
    ("unnest", 3): [T, N, N],
    ("normalize", 1): [T],
    ("xmlelement", 2): [N, T],
    ("group_concat", 1): [A],
    ("group_concat", 2): [A, N],
    ("current_time", 1): [N],
    ("current_timestamp", 1): [N],
    ("localtime", 1): [N],
    ("localtimestamp", 1): [N],
    # curated
    ("any_value", 1): [A],
    ("array_agg", 1): [A],
    ("avg", 1): [A],
    ("bit_and", 1): [A],
    ("bit_or", 1): [A],
    ("bit_xor", 1): [A],
    ("bool_and", 1): [A],
    ("bool_or", 1): [A],
    ("corr", 2): [A, A],
    ("count", 1): [A],
    ("covar_pop", 2): [A, A],
    ("covar_samp", 2): [A, A],
    ("cume_dist", 2): [W, W],
    ("dense_rank", 2): [W, W],
    ("every", 1): [A],
    ("json_agg", 1): [A],
    ("json_agg_strict", 1): [A],
    ("json_object_agg", 2): [A, A],
    ("json_object_agg_strict", 2): [A, A],
    ("json_object_agg_unique", 2): [A, A],
    ("json_object_agg_unique_strict", 2): [A, A],
    ("jsonb_agg", 1): [A],
    ("jsonb_agg_strict", 1): [A],
    ("jsonb_object_agg", 2): [A, A],
    ("jsonb_object_agg_strict", 2): [A, A],
    ("jsonb_object_agg_unique", 2): [A, A],
    ("jsonb_object_agg_unique_strict", 2): [A, A],
    ("max", 1): [A],
    ("min", 1): [A],
    ("mode", 1): [A],
    ("percent_rank", 2): [W, W],
    ("percentile_cont", 2): [N, A],
    ("percentile_disc", 2): [N, A],
    ("range_agg", 1): [A],
    ("range_intersect_agg", 1): [A],
    ("rank", 2): [W, W],
    ("regr_avgx", 2): [A, A],
    ("regr_avgy", 2): [A, A],
    ("regr_count", 2): [A, A],
    ("regr_intercept", 2): [A, A],
    ("regr_r2", 2): [A, A],
    ("regr_slope", 2): [A, A],
    ("regr_sxx", 2): [A, A],
    ("regr_sxy", 2): [A, A],
    ("regr_syy", 2): [A, A],
    ("stddev", 1): [A],
    ("stddev_pop", 1): [A],
    ("stddev_samp", 1): [A],
    ("string_agg", 2): [A, N],
    ("sum", 1): [A],
    ("var_pop", 1): [A],
    ("var_samp", 1): [A],
    ("variance", 1): [A],
    ("xmlagg", 1): [A],
    ("array_fill", 2): [T, N],
    ("array_fill", 3): [T, N, N],
    ("array_length", 2): [T, N],
    ("array_lower", 2): [T, N],
    ("array_position", 2): [T, N],
    ("array_position", 3): [T, N, N],
    ("array_positions", 2): [T, N],
    ("array_remove", 2): [T, N],
    ("array_replace", 3): [T, N, T],
    ("array_sample", 2): [T, N],
    ("array_sort", 1): [T],
    ("array_sort", 2): [T, N],
    ("array_sort", 3): [T, N, N],
    ("array_to_json", 1): [T],
    ("array_to_json", 2): [T, N],
    ("array_to_string", 2): [T, N],
    ("array_to_string", 3): [T, N, N],
    ("array_upper", 2): [T, N],
    ("btrim", 1): [T],
    ("btrim", 2): [T, N],
    ("coalesce", 1): [C],
    ("coalesce", 2): [C, C],
    ("coalesce", 3): [C, C, C],
    ("col_description", 2): [N, N],
    ("concat_ws", 2): [N, T],
    ("convert", 3): [T, N, N],
    ("convert_from", 2): [T, N],
    ("convert_to", 2): [T, N],
    ("current_schemas", 1): [N],
    ("current_setting", 1): [N],
    ("current_setting", 2): [N, N],
    ("currval", 1): [N],
    ("date_add", 2): [T, N],
    ("date_add", 3): [T, N, N],
    ("date_bin", 3): [N, T, N],
    ("date_part", 2): [N, T],
    ("date_subtract", 2): [T, N],
    ("date_subtract", 3): [T, N, N],
    ("date_trunc", 2): [N, T],
    ("date_trunc", 3): [N, T, N],
    ("daterange", 2): [T, T],
    ("daterange", 3): [T, T, N],
    ("decode", 2): [T, N],
    ("encode", 2): [T, N],
    ("extract", 2): [N, T],
    ("format", 1): [N],
    ("format", 2): [N, T],
    ("format_type", 2): [N, N],
    ("generate_subscripts", 2): [T, N],
    ("generate_subscripts", 3): [T, N, N],
    ("get_bit", 2): [T, N],
    ("get_byte", 2): [T, N],
    ("greatest", 1): [C],
    ("greatest", 2): [C, C],
    ("greatest", 3): [C, C, C],
    ("int4range", 2): [T, T],
    ("int4range", 3): [T, T, N],
    ("int8range", 2): [T, T],
    ("int8range", 3): [T, T, N],
    ("is_normalized", 2): [T, N],
    ("json_array_element", 2): [T, N],
    ("json_array_element_text", 2): [T, N],
    ("json_extract_path", 2): [T, N],
    ("json_extract_path_text", 2): [T, N],
    ("json_object_field", 2): [T, N],
    ("json_object_field_text", 2): [T, N],
    ("json_strip_nulls", 2): [T, N],
    ("json_to_tsvector", 2): [T, N],
    ("json_to_tsvector", 3): [N, T, N],
    ("jsonb_array_element", 2): [T, N],
    ("jsonb_array_element_text", 2): [T, N],
    ("jsonb_delete", 2): [T, N],
    ("jsonb_delete_path", 2): [T, N],
    ("jsonb_exists", 2): [T, N],
    ("jsonb_exists_all", 2): [T, N],
    ("jsonb_exists_any", 2): [T, N],
    ("jsonb_extract_path", 2): [T, N],
    ("jsonb_extract_path_text", 2): [T, N],
    ("jsonb_insert", 4): [T, N, T, N],
    ("jsonb_object_field", 2): [T, N],
    ("jsonb_object_field_text", 2): [T, N],
    ("jsonb_path_exists", 4): [T, N, N, N],
    ("jsonb_path_exists_tz", 4): [T, N, N, N],
    ("jsonb_path_match", 4): [T, N, N, N],
    ("jsonb_path_match_tz", 4): [T, N, N, N],
    ("jsonb_path_query", 4): [T, N, N, N],
    ("jsonb_path_query_array", 4): [T, N, N, N],
    ("jsonb_path_query_array_tz", 4): [T, N, N, N],
    ("jsonb_path_query_first", 4): [T, N, N, N],
    ("jsonb_path_query_first_tz", 4): [T, N, N, N],
    ("jsonb_path_query_tz", 4): [T, N, N, N],
    ("jsonb_set", 4): [T, N, T, N],
    ("jsonb_set_lax", 5): [T, N, T, N, N],
    ("jsonb_strip_nulls", 2): [T, N],
    ("jsonb_to_tsvector", 2): [T, N],
    ("jsonb_to_tsvector", 3): [N, T, N],
    ("lag", 1): [T],
    ("lag", 2): [T, N],
    ("lag", 3): [T, N, T],
    ("lead", 1): [T],
    ("lead", 2): [T, N],
    ("lead", 3): [T, N, T],
    ("least", 1): [C],
    ("least", 2): [C, C],
    ("least", 3): [C, C, C],
    ("left", 2): [T, N],
    ("length", 1): [T],
    ("length", 2): [T, N],
    ("lpad", 2): [T, N],
    ("lpad", 3): [T, N, T],
    ("ltrim", 1): [T],
    ("ltrim", 2): [T, N],
    ("nextval", 1): [N],
    ("normalize", 2): [T, N],
    ("nth_value", 2): [T, N],
    ("ntile", 1): [N],
    ("nullif", 2): [T, C],
    ("numrange", 2): [T, T],
    ("numrange", 3): [T, T, N],
    ("obj_description", 1): [N],
    ("obj_description", 2): [N, N],
    ("overlay", 3): [T, T, N],
    ("overlay", 4): [T, T, N, N],
    ("parse_ident", 2): [T, N],
    ("pg_get_viewdef", 1): [N],
    ("pg_get_viewdef", 2): [N, N],
    ("pg_sleep", 1): [N],
    ("phraseto_tsquery", 1): [T],
    ("phraseto_tsquery", 2): [N, T],
    ("plainto_tsquery", 1): [T],
    ("plainto_tsquery", 2): [N, T],
    ("position", 2): [T, N],
    ("random", 2): [N, N],
    ("random_normal", 2): [N, N],
    ("regexp_count", 2): [T, N],
    ("regexp_count", 3): [T, N, N],
    ("regexp_count", 4): [T, N, N, N],
    ("regexp_instr", 2): [T, N],
    ("regexp_instr", 3): [T, N, N],
    ("regexp_instr", 4): [T, N, N, N],
    ("regexp_instr", 5): [T, N, N, N, N],
    ("regexp_instr", 6): [T, N, N, N, N, N],
    ("regexp_instr", 7): [T, N, N, N, N, N, N],
    ("regexp_like", 2): [T, N],
    ("regexp_like", 3): [T, N, N],
    ("regexp_match", 2): [T, N],
    ("regexp_match", 3): [T, N, N],
    ("regexp_matches", 2): [T, N],
    ("regexp_matches", 3): [T, N, N],
    ("regexp_replace", 3): [T, N, T],
    ("regexp_replace", 4): [T, N, T, N],
    ("regexp_replace", 5): [T, N, T, N, N],
    ("regexp_replace", 6): [T, N, T, N, N, N],
    ("regexp_split_to_array", 2): [T, N],
    ("regexp_split_to_array", 3): [T, N, N],
    ("regexp_split_to_table", 2): [T, N],
    ("regexp_split_to_table", 3): [T, N, N],
    ("regexp_substr", 2): [T, N],
    ("regexp_substr", 3): [T, N, N],
    ("regexp_substr", 4): [T, N, N, N],
    ("regexp_substr", 5): [T, N, N, N, N],
    ("regexp_substr", 6): [T, N, N, N, N, N],
    ("repeat", 2): [T, N],
    ("replace", 3): [T, N, T],
    ("right", 2): [T, N],
    ("round", 1): [T],
    ("round", 2): [T, N],
    ("row_to_json", 1): [T],
    ("row_to_json", 2): [T, N],
    ("rpad", 2): [T, N],
    ("rpad", 3): [T, N, T],
    ("rtrim", 1): [T],
    ("rtrim", 2): [T, N],
    ("set_bit", 3): [T, N, T],
    ("set_byte", 3): [T, N, T],
    ("set_config", 3): [N, N, N],
    ("set_masklen", 2): [T, N],
    ("setseed", 1): [N],
    ("setval", 2): [N, T],
    ("setval", 3): [N, T, N],
    ("setweight", 2): [T, N],
    ("setweight", 3): [T, N, N],
    ("shobj_description", 2): [N, N],
    ("split_part", 3): [T, N, N],
    ("starts_with", 2): [T, N],
    ("string_to_array", 2): [T, N],
    ("string_to_array", 3): [T, N, N],
    ("string_to_table", 2): [T, N],
    ("string_to_table", 3): [T, N, N],
    ("strpos", 2): [T, N],
    ("substr", 2): [T, N],
    ("substr", 3): [T, N, N],
    ("substring", 2): [T, N],
    ("substring", 3): [T, N, N],
    ("timezone", 1): [N],
    ("timezone", 2): [N, T],
    ("to_ascii", 1): [T],
    ("to_ascii", 2): [T, N],
    ("to_char", 2): [T, N],
    ("to_date", 2): [T, N],
    ("to_number", 2): [T, N],
    ("to_timestamp", 1): [T],
    ("to_timestamp", 2): [T, N],
    ("to_tsquery", 1): [T],
    ("to_tsquery", 2): [N, T],
    ("to_tsvector", 1): [T],
    ("to_tsvector", 2): [N, T],
    ("translate", 3): [T, N, T],
    ("trim_array", 2): [T, N],
    ("trunc", 1): [T],
    ("trunc", 2): [T, N],
    ("ts_delete", 2): [T, N],
    ("ts_filter", 2): [T, N],
    ("ts_headline", 2): [T, T],
    ("ts_headline", 3): [T, T, T],
    ("ts_headline", 4): [N, T, T, N],
    ("ts_rank", 2): [T, T],
    ("ts_rank", 3): [T, T, T],
    ("ts_rank", 4): [N, T, T, N],
    ("ts_rank_cd", 2): [T, T],
    ("ts_rank_cd", 3): [T, T, T],
    ("ts_rank_cd", 4): [N, T, T, N],
    ("tsquery_phrase", 3): [T, T, N],
    ("tsrange", 2): [T, T],
    ("tsrange", 3): [T, T, N],
    ("tstzrange", 2): [T, T],
    ("tstzrange", 3): [T, T, N],
    ("unnest", 1): [T],
    ("uuidv7", 1): [N],
    ("websearch_to_tsquery", 1): [T],
    ("websearch_to_tsquery", 2): [N, T],
    ("width_bucket", 2): [T, N],
    ("width_bucket", 4): [T, N, N, N],
    ("xmlexists", 2): [N, T],
    ("xpath", 2): [N, T],
    ("xpath", 3): [N, T, N],
    ("xpath_exists", 2): [N, T],
    ("xpath_exists", 3): [N, T, N],
    # catalog
    ("brin_desummarize_range", 2): [N, T],
    ("brin_summarize_new_values", 1): [N],
    ("brin_summarize_range", 2): [N, T],
    ("gin_clean_pending_list", 1): [N],
    ("pg_basetype", 1): [N],
    ("pg_column_is_updatable", 3): [N, T, T],
    ("pg_extension_config_dump", 2): [N, T],
    ("pg_get_replica_identity_index", 1): [N],
    ("pg_get_sequence_data", 1): [N],
    ("pg_import_system_collations", 1): [N],
    ("pg_index_column_has_property", 3): [N, T, T],
    ("pg_index_has_property", 2): [N, T],
    ("pg_indexes_size", 1): [N],
    ("pg_nextoid", 3): [N, T, N],
    ("pg_partition_ancestors", 1): [N],
    ("pg_partition_root", 1): [N],
    ("pg_partition_tree", 1): [N],
    ("pg_relation_filenode", 1): [N],
    ("pg_relation_filepath", 1): [N],
    ("pg_relation_is_publishable", 1): [N],
    ("pg_relation_is_updatable", 2): [N, T],
    ("pg_relation_size", 1): [N],
    ("pg_relation_size", 2): [N, T],
    ("pg_sequence_last_value", 1): [N],
    ("pg_table_size", 1): [N],
    ("pg_total_relation_size", 1): [N],
    ("regclassout", 1): [N],
    ("regclasssend", 1): [N],
    ("regcollationout", 1): [N],
    ("regcollationsend", 1): [N],
    ("regconfigout", 1): [N],
    ("regconfigsend", 1): [N],
    ("regdictionaryout", 1): [N],
    ("regdictionarysend", 1): [N],
    ("regnamespaceout", 1): [N],
    ("regnamespacesend", 1): [N],
    ("regoperatorout", 1): [N],
    ("regoperatorsend", 1): [N],
    ("regoperout", 1): [N],
    ("regopersend", 1): [N],
    ("regprocedureout", 1): [N],
    ("regproceduresend", 1): [N],
    ("regprocout", 1): [N],
    ("regprocsend", 1): [N],
    ("regroleout", 1): [N],
    ("regrolesend", 1): [N],
    ("regtypeout", 1): [N],
    ("regtypesend", 1): [N],
    ("table_to_xml", 4): [N, T, T, T],
    ("table_to_xml_and_xmlschema", 4): [N, T, T, T],
    ("table_to_xmlschema", 4): [N, T, T, T],
    ("ts_debug", 1): [T],
    ("ts_debug", 2): [N, T],
    ("ts_lexize", 2): [N, T],
    ("tsquery_phrase", 2): [T, T],
}
