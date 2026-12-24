// Registers declared in generate blocks, named in full by an SDC file (#476).
// Each crosses from ca to cb.
module leaf (input logic ca, cb, d, output logic q, r);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  if (1) begin : gg
    logic a_q, b_q;
    always_ff @(posedge ca) a_q <= ~d;
    always_ff @(posedge ca) b_q <= d;
    always_ff @(posedge cb) r <= a_q ^ b_q;
  end
endmodule

module mid (input logic ca, cb, d, output logic [1:0] w);
  leaf v (.ca(ca), .cb(cb), .d(d), .q(w[0]), .r(w[1]));
endmodule

module top (input logic ca, cb, input logic [7:0] d, output logic [7:0] q, output logic [3:0] w);
  if (1) begin : gt
    logic t_q;
    always_ff @(posedge ca) t_q <= d[0];
    always_ff @(posedge cb) q[0] <= t_q;
    if (1) begin : nn
      logic [3:0] n_q;
      always_ff @(posedge ca) n_q <= d[4:1];
      always_ff @(posedge cb) q[1] <= n_q[0];
    end
  end
  for (genvar i = 0; i < 2; i++) begin : lp
    logic l_q;
    always_ff @(posedge ca) l_q <= d[i];
    always_ff @(posedge cb) q[2 + i] <= l_q;
  end
  if (1) begin
    logic x_q;
    always_ff @(posedge ca) x_q <= d[5];
    always_ff @(posedge cb) q[4] <= x_q;
  end
  leaf u (.ca(ca), .cb(cb), .d(d[6]), .q(w[0]), .r(w[1]));
  mid m (.ca(ca), .cb(cb), .d(d[7]), .w(w[3:2]));
endmodule
