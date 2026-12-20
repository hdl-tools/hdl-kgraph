// #251: the worked `[cdc] same_clock` example of docs/usage/analyses.md, in
// the shape of a SoC with a PLL stub. The reference clock goes through a
// scan clock mux (`clk_i`, or `scan_clk_i` in scan mode) and leaves the PLL
// subsystem as `ref_clk_o`; the stub passes the reference straight through
// (`assign out_clk_o = ref_clk_i`), and a generate picks the core clock: the
// stub output as is, or a second scan mux for a real PLL. The tool elaborates
// neither the mux nor the generate, so `clk_i`, the reference (`pll_ref_clk`)
// and `core_clk` are three domains, and the registers between them cross.
// The documented group declares the three one clock for a stub build in
// functional mode; the JTAG clock `tck_i` is undeclared and stays reported.

module sp_dft_clk_mux (
    input  logic clk_i,
    input  logic scan_clk_i,
    input  logic sel_i,
    output logic clk_o
);
  assign clk_o = sel_i ? scan_clk_i : clk_i;
endmodule

module sp_pll_stub (
    input  logic ref_clk_i,
    input  logic rst_ni,
    output logic out_clk_o,
    output logic locked_o
);
  logic locked_q;
  always_ff @(posedge ref_clk_i or negedge rst_ni)
    if (!rst_ni) locked_q <= 1'b0;
    else locked_q <= 1'b1;
  assign locked_o  = locked_q;
  assign out_clk_o = ref_clk_i;
endmodule

module sp_pll_subsystem #(
    parameter string PLL_IMPL = "STUB"
) (
    input  logic clk_i,
    input  logic rst_ni,
    input  logic scan_clk_i,
    input  logic scan_mode_i,
    output logic core_clk,
    output logic core_rst_n,
    output logic locked_o,
    output logic ref_clk_o
);
  logic ref_clk_w, pll_clk_w, locked, core_rst_q;

  sp_dft_clk_mux u_ref_cm (
      .clk_i     (clk_i),
      .scan_clk_i(scan_clk_i),
      .sel_i     (scan_mode_i),
      .clk_o     (ref_clk_w)
  );
  assign ref_clk_o = ref_clk_w;

  sp_pll_stub u_pll (
      .ref_clk_i(ref_clk_w),
      .rst_ni   (rst_ni),
      .out_clk_o(pll_clk_w),
      .locked_o (locked)
  );

  if (PLL_IMPL == "STUB") begin : g_core_clk_stub
    assign core_clk = pll_clk_w;
  end else begin : g_core_clk_pll
    sp_dft_clk_mux u_core_cm (
        .clk_i     (pll_clk_w),
        .scan_clk_i(scan_clk_i),
        .sel_i     (scan_mode_i),
        .clk_o     (core_clk)
    );
  end

  // The core reset is released on the reference clock once the PLL locks.
  always_ff @(posedge ref_clk_w or negedge rst_ni)
    if (!rst_ni) core_rst_q <= 1'b0;
    else core_rst_q <= locked;
  assign core_rst_n = core_rst_q;
  assign locked_o   = locked;
endmodule

module sp_soc (
    input  logic       clk_i,
    input  logic       rst_ni,
    input  logic       scan_clk_i,
    input  logic       scan_mode_i,
    input  logic       tck_i,
    input  logic [7:0] d_i,
    output logic [7:0] q_o,
    output logic [7:0] tdo_o
);
  logic core_clk, core_rst_n, pll_locked, pll_ref_clk;

  sp_pll_subsystem u_pll_sub (
      .clk_i      (clk_i),
      .rst_ni     (rst_ni),
      .scan_clk_i (scan_clk_i),
      .scan_mode_i(scan_mode_i),
      .core_clk   (core_clk),
      .core_rst_n (core_rst_n),
      .locked_o   (pll_locked),
      .ref_clk_o  (pll_ref_clk)
  );

  logic [7:0] in_q, core_q, ref_q;

  // Launched in clk_i.
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) in_q <= '0;
    else in_q <= d_i;

  // clk_i -> core_clk; its reset is launched on the reference clock.
  always_ff @(posedge core_clk or negedge core_rst_n)
    if (!core_rst_n) core_q <= '0;
    else core_q <= in_q;

  // core_clk -> the reference clock.
  always_ff @(posedge pll_ref_clk) ref_q <= core_q;

  // The reference clock -> clk_i.
  always_ff @(posedge clk_i) q_o <= ref_q ^ {8{pll_locked}};

  // core_clk -> tck_i: a clock the group does not declare.
  always_ff @(posedge tck_i) tdo_o <= core_q;
endmodule
