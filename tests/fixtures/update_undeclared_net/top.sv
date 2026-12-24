// #495: `n` is not declared (an implicit net). It exists in the graph as long as
// a port is connected to it.
module top(output logic q);
  leaf u(.a(n), .y(q));
endmodule
