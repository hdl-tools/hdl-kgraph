// The reset flop rst_q (ca) resets q (cb); black boxes watch it in g and
// watch d in top.
module top(input logic ca, cb, por_n, d, output logic q, m, n);
  logic rst_q;
  always_ff @(posedge ca or negedge por_n)
    if (!por_n) rst_q <= 1'b0;
    else rst_q <= 1'b1;
  always_ff @(posedge cb or negedge rst_q)
    if (!rst_q) q <= 1'b0;
    else q <= d;
  bbcell u_mon (.RST(d), .Y(m));
  if (1) begin : g
    bbcell u_mon (.RST(rst_q), .Y(n));
  end
endmodule
