// Registers declared in generate blocks (#476). Each crosses from ca to cb.
module leaf (input logic ca, cb, d, output logic q, r);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  if (1) begin : gg
    logic a_q;
    logic b_q;
    always_ff @(posedge ca) a_q <= ~d;
    always_ff @(posedge ca) b_q <= d;
    always_ff @(posedge cb) r <= a_q ^ b_q;
  end
endmodule

module kinds #(parameter P = 0) (input logic ca, cb, input logic [7:0] d, output logic [7:0] q);
  if (P) begin : arm
    logic if_q;
    always_ff @(posedge ca) if_q <= d[0];
    always_ff @(posedge cb) q[0] <= if_q;
  end else begin : arm
    logic else_q;
    always_ff @(posedge ca) else_q <= d[1];
    always_ff @(posedge cb) q[1] <= else_q;
  end
  for (genvar i = 0; i < 2; i++) begin : lp
    logic loop_q;
    always_ff @(posedge ca) loop_q <= d[2 + i];
    always_ff @(posedge cb) q[2 + i] <= loop_q;
  end
  case (P)
    0: begin : cs
      if (1) begin : inner
        logic nest_q;
        always_ff @(posedge ca) nest_q <= d[4];
        always_ff @(posedge cb) q[4] <= nest_q;
      end
    end
    default: ;
  endcase
  if (1) begin
    logic bare_q;
    always_ff @(posedge ca) bare_q <= d[5];
    always_ff @(posedge cb) q[5] <= bare_q;
  end
endmodule

module top (input logic ca, cb, input logic [7:0] d, output logic [7:0] q, output logic [3:0] w);
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(w[0]), .r(w[1]));
  leaf v (.ca(ca), .cb(cb), .d(d[1]), .q(w[2]), .r(w[3]));
  kinds k (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
