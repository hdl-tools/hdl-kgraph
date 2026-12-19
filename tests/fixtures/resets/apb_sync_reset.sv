// #226: bus-protocol reset names. `presetn` (AMBA APB, active low) used as a
// synchronous reset: a single-edge process, so the if-template (#212) does not
// apply and only the name rule can say it is a reset. Unrecognised, it got no
// RESETS edge, its tests were recorded as data reads, and logic driving it
// carried a clock domain into it as if it were data (a CDC crossing).
module apb_sync_slave (
    input  logic        pclk,
    input  logic        presetn,
    input  logic        psel,
    input  logic        penable,
    input  logic        pwrite,
    input  logic [31:0] pwdata,
    input  logic [31:0] status_i,
    output logic [31:0] prdata
);
  logic [31:0] ctrl_q;
  always_ff @(posedge pclk) begin
    if (!presetn) ctrl_q <= '0;
    else if (psel && penable && pwrite) ctrl_q <= pwdata;
  end
  always_ff @(posedge pclk) begin
    if (!presetn) prdata <= '0;
    else if (psel && !pwrite) prdata <= status_i;
  end
endmodule

// The SoC shape: `presetn` combined from a system-clock register two
// processes deep. A reset net takes a domain through one process at most
// (#213), so this is no crossing -- unless `presetn` is not recognised as a
// reset, when it was carried the whole way and reported as a sys_clk -> pclk
// crossing read as data. `status_q`, a genuine crossing, stays reported.
module apb_sync_top (
    input  logic        sys_clk,
    input  logic        pclk,
    input  logic        por_n,
    input  logic        psel,
    input  logic        penable,
    input  logic        pwrite,
    input  logic [31:0] pwdata,
    input  logic [31:0] status_d,
    output logic [31:0] prdata
);
  logic sys_rst_q, rst_g, presetn;
  logic [31:0] status_q;
  always_ff @(posedge sys_clk) sys_rst_q <= por_n;
  always_ff @(posedge sys_clk) status_q <= status_d;
  assign rst_g = sys_rst_q | ~por_n;
  assign presetn = rst_g & por_n;
  apb_sync_slave u_slave (
      .pclk(pclk),
      .presetn(presetn),
      .psel(psel),
      .penable(penable),
      .pwrite(pwrite),
      .pwdata(pwdata),
      .status_i(status_q),
      .prdata(prdata)
  );
endmodule

// AHB and AXI spellings of the same synchronous reset, one per process.
module ahb_axi_sync_resets (
    input  logic hclk,
    input  logic hresetn,
    input  logic aclk,
    input  logic s_axi_aresetn,
    input  logic d,
    output logic h_q,
    output logic a_q
);
  always_ff @(posedge hclk) if (!hresetn) h_q <= 1'b0; else h_q <= d;
  always_ff @(posedge aclk) if (!s_axi_aresetn) a_q <= 1'b0; else a_q <= d;
endmodule
