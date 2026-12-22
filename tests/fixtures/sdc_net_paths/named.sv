// #388: Vivado / SV-form get_nets paths through an instance-array element
// (u[1]/a_q), a generate scope (g[2].on.w/a_q) or a flattened name
// (g_2__on_w/a_q), next to plain instances whose names a glob reading of
// the index would match (u1, u7).
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [2:0] d, e, input logic [1:0] f,
           output logic [2:0] q, r, output logic [1:0] s);
  leaf u [2:0] (.ca(ca), .cb(cb), .d(d), .q(q));
  leaf u1 (.ca(ca), .cb(cb), .d(f[0]), .q(s[0]));
  leaf u7 (.ca(ca), .cb(cb), .d(f[1]), .q(s[1]));
  for (genvar i = 0; i < 3; i++) begin : g
    if (i != 1) begin : on
      leaf w(.ca(ca), .cb(cb), .d(e[i]), .q(r[i]));
    end else begin : off
      assign r[i] = e[i];
    end
  end
endmodule
