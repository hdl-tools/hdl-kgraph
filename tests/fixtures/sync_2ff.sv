// #190: a single-bit 2-FF synchronizer in one always_ff block (in-process
// chain). Expect synchronizer {n_flop, stages 2, structure}.
module sync_2ff_top (
    input  logic clk_a,
    input  logic clk_b,
    input  logic rst_n,
    input  logic d,
    output logic q
);
  logic a_q;
  logic m_q;
  logic s_q;

  always_ff @(posedge clk_a) a_q <= d;

  always_ff @(posedge clk_b or negedge rst_n) begin
    if (!rst_n) begin
      m_q <= 1'b0;
      s_q <= 1'b0;
    end else begin
      m_q <= a_q;
      s_q <= m_q;
    end
  end

  assign q = s_q;
endmodule
