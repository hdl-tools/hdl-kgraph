// The modules the port expressions of #520 connect to.
module cap (input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module sync (input logic cb, d, output logic q);
  logic m;
  always_ff @(posedge cb) begin
    m <= d;
    q <= m;
  end
endmodule

module sync2 (input logic cb, input logic [1:0] d, output logic [1:0] q);
  logic [1:0] m;
  always_ff @(posedge cb) begin
    m <= d;
    q <= m;
  end
endmodule

module rcap (input logic cb, rn, d, output logic q);
  always_ff @(posedge cb or negedge rn)
    if (!rn) q <= 1'b0;
    else q <= d;
endmodule

module src (input logic ca, d, output logic [1:0] q);
  always_ff @(posedge ca) q <= {q[0], d};
endmodule

module inv (input logic d, output logic q);
  assign q = ~d;
endmodule
