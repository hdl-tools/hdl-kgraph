// #757: concatenations with a struct member behind a net, in parentheses.
module sub(input logic [2:0] i, output logic o);
  assign o = ^i;
endmodule

module top(input logic ca, cb, d, output logic [7:0] q);
  typedef struct packed { logic a, b; } st;
  st s;
  logic [1:0] v, x;
  logic y, w, u, t;

  always_ff @(posedge ca) v <= {d, d};
  always_ff @(posedge ca) s <= {d, d};

  assign y = ({v[1], s.b} == 2'b11);
  assign x = (d ? {v[1], s.b} : 2'b0);
  always_comb if (d && ({s.a, s.b, v} == 4'd3)) w = 1'b1; else w = 1'b0;
  sub u_sub (.i(({d, s.a, s.b})), .o(u));
  always_comb begin
    t = d;
    case (({v[0], s.a})) 2'b01: t = 1'b1; default: t = 1'b0; endcase
  end

  always_ff @(posedge cb) begin
    q[0] <= y;
    q[2:1] <= x;
    q[3] <= w;
    q[4] <= u;
    q[5] <= t;
    if (d) q[6] <= ^({v[1], s.b});
  end
  always_ff @(posedge ca) q[7] <= ({v[1], s.b} == 2'b10);
endmodule
