// #235: a 4-phase req/ack bus bridge (the apb_cdc_bridge shape). Only the
// req and ack levels cross, each through a synchronizer module; the command
// is captured in the destination under an enable derived from the
// synchronized request, and the response back under the synchronized ack.
module hs_sync #(
    parameter int STAGES = 2
) (
    input  logic clk_i,
    input  logic d_i,
    output logic q_o
);
  logic [STAGES-1:0] sync_q;
  always_ff @(posedge clk_i) sync_q <= {sync_q[STAGES-2:0], d_i};
  assign q_o = sync_q[STAGES-1];
endmodule

module hs_bridge (
    input  logic        s_clk,
    input  logic        m_clk,
    input  logic        s_sel,
    input  logic [11:0] s_addr,
    input  logic [31:0] s_wdata,
    input  logic [31:0] m_rdata,
    input  logic        m_ready,
    output logic [11:0] m_addr,
    output logic [31:0] m_wdata,
    output logic [31:0] s_rdata
);
  // Source: hold the command, raise req until the ack returns.
  logic        req_q;
  logic [11:0] cmd_addr_q;
  logic [31:0] cmd_wdata_q;
  logic        ack_s;
  always_ff @(posedge s_clk) begin
    if (s_sel && !req_q) begin
      cmd_addr_q  <= s_addr;
      cmd_wdata_q <= s_wdata;
      req_q       <= 1'b1;
    end else if (ack_s) begin
      req_q <= 1'b0;
    end
  end

  logic req_m;
  hs_sync u_req_sync (.clk_i(m_clk), .d_i(req_q), .q_o(req_m));

  // Destination: start on an armed, synchronized request.
  logic armed_q, busy_q, d_start;
  assign d_start = !busy_q && armed_q && req_m;
  always_ff @(posedge m_clk) begin
    if (d_start) begin
      m_addr  <= cmd_addr_q;
      m_wdata <= cmd_wdata_q;
      armed_q <= 1'b0;
      busy_q  <= 1'b1;
    end else if (!req_m) begin
      armed_q <= 1'b1;
    end else if (m_ready) begin
      busy_q <= 1'b0;
    end
  end

  logic        ack_q;
  logic [31:0] resp_rdata_q;
  always_ff @(posedge m_clk) begin
    if (busy_q && m_ready) begin
      resp_rdata_q <= m_rdata;
      ack_q        <= 1'b1;
    end else if (ack_q && !req_m) begin
      ack_q <= 1'b0;
    end
  end

  hs_sync u_ack_sync (.clk_i(s_clk), .d_i(ack_q), .q_o(ack_s));

  always_ff @(posedge s_clk) begin
    if (ack_s) s_rdata <= resp_rdata_q;
  end
endmodule

// A toggle request whose edge is detected in the destination: once
// combinationally, once registered (the registered pulse is new in #235).
module hs_edge (
    input  logic        s_clk,
    input  logic        m_clk,
    input  logic        go,
    input  logic [7:0]  payload,
    output logic [7:0]  cap_comb,
    output logic [7:0]  cap_reg,
    output logic [7:0]  cap_reg_gated
);
  logic       tog_q;
  logic [7:0] edge_comb_q, edge_reg_q, edge_gated_q;
  always_ff @(posedge s_clk) begin
    if (go) begin
      tog_q        <= ~tog_q;
      edge_comb_q  <= payload;
      edge_reg_q   <= payload;
      edge_gated_q <= payload;
    end
  end

  logic tog_m1, tog_m2, tog_m3;
  always_ff @(posedge m_clk) begin
    tog_m1 <= tog_q;
    tog_m2 <= tog_m1;
  end
  always_ff @(posedge m_clk) tog_m3 <= tog_m2;

  logic tog_edge;
  assign tog_edge = tog_m2 ^ tog_m3;
  always_ff @(posedge m_clk) if (tog_edge) cap_comb <= edge_comb_q;

  logic pulse_q;
  always_ff @(posedge m_clk) pulse_q <= tog_m2 ^ tog_m3;
  always_ff @(posedge m_clk) if (pulse_q) cap_reg <= edge_reg_q;

  logic enable_q, gate;
  always_ff @(posedge m_clk) enable_q <= ~cap_reg_gated[0];
  assign gate = pulse_q && enable_q;
  always_ff @(posedge m_clk) if (gate) cap_reg_gated <= edge_gated_q;
endmodule
